"""Loopback-only Sill browser bridge behind Tailscale Serve (Python 3.11+)."""
import argparse
import asyncio
import getpass
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import ssl
import struct
import sys

from aiohttp import web, WSMsgType

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / 'Scripts'))
from sillwire import b64u, b64u_decode, damm, ensure_identity, macid, msg, spki

IDENTITY = Path.home() / 'Library/Application Support/Sill Browser'
MAX_FRAME = 32 * 1024 * 1024


async def receive(reader):
    header = await reader.readexactly(14)
    kind, _, key, size = struct.unpack('>BdBI', header)
    if size > MAX_FRAME:
        raise ValueError('Oversize Sill message')
    return kind, key, await reader.readexactly(size)


def packet(kind, value):
    return msg(kind, json.dumps(value, allow_nan=False).encode())


async def connect(port, alpn, identity, pin=None):
    key, cert, _ = identity
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE  # Self-signed host authenticated by its pairing proof / saved SPKI.
    ctx.load_cert_chain(cert, key)
    ctx.set_alpn_protocols([alpn])
    reader, writer = await asyncio.wait_for(asyncio.open_connection(
        '127.0.0.1', port, ssl=ctx, server_hostname='sill'), 8)
    peer = writer.get_extra_info('ssl_object')
    fingerprint = hashlib.sha256(spki(peer.getpeercert(True))).digest()
    if peer.selected_alpn_protocol() != alpn or (pin is not None and fingerprint != pin):
        writer.close()
        raise ValueError('Sill protocol or paired Mac identity mismatch')
    return reader, writer, fingerprint


async def pair(port, identity, code):
    reader, writer, host = await connect(port, 'sill-pair/1', identity)
    try:
        key = hashlib.pbkdf2_hmac('sha256', code.encode(), b'sill-pair-v1' + host, 600000)
        device = identity[2]
        def proof(label, fingerprints):
            return hmac.digest(key, b'sill-pair-v1 ' + label + b'\0' + fingerprints, 'sha256')
        writer.write(packet(19, dict(v=1, method='code', name='Sill Browser', model='Chrome bridge',
                                     proof=b64u(proof(b'device', device + host)))))
        kind, _, raw = await asyncio.wait_for(receive(reader), 15)
        result = json.loads(raw)
        if kind != 20 or not result.get('ok'):
            raise ValueError('Pairing refused: ' + str(result.get('reason', 'unknown')))
        if result.get('macID') != macid(host) or not hmac.compare_digest(
                proof(b'mac', host + device), b64u_decode(result.get('proof', ''))):
            raise ValueError('Invalid pairing proof')
        return host
    finally:
        writer.close()


async def relay(ws, reader, writer):
    writer.write(packet(23, {'protocol': 1, 'appVersion': '0.1', 'device': 'Sill Browser'}))

    async def downstream():
        while True:
            kind, key, payload = await receive(reader)
            if kind in (0, 1, 2, 22):
                await ws.send_bytes(bytes([kind, key]) + payload)
                if kind == 22:
                    return

    async def upstream():
        async for event in ws:
            if event.type != WSMsgType.TEXT:
                return
            kind, value = json.loads(event.data)
            if kind in (6, 8, 9):
                writer.write(packet(kind, value))
            elif kind == 44:
                writer.write(msg(44))
            else:
                raise ValueError('Unsupported request')
            await writer.drain()

    async def heartbeat():
        while True:
            writer.write(msg(10, struct.pack('>d', asyncio.get_running_loop().time())))
            await writer.drain()
            await asyncio.sleep(0.5)

    tasks = [asyncio.create_task(f()) for f in (downstream, upstream, heartbeat)]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def application(origin, token, port, identity, pin):
    async def asset(request):
        name = request.path.strip('/') or 'index.html'
        if name not in ('index.html', 'client.js', 'style.css'):
            raise web.HTTPNotFound()
        return web.FileResponse(HERE / name, headers={
            'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer',
            'Content-Security-Policy': "default-src 'self'; connect-src " + origin.replace('https:', 'wss:') +
                                       "; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"})

    async def session(request):
        if request.headers.get('Origin') != origin:
            raise web.HTTPForbidden()
        ws = web.WebSocketResponse(max_msg_size=16384, heartbeat=20, compress=False)
        await ws.prepare(request)
        writer = None
        try:
            auth = await ws.receive(timeout=5)
            if auth.type != WSMsgType.TEXT or not secrets.compare_digest(auth.data.encode(), token.encode()):
                await ws.close(code=1008, message=b'Access key rejected')
                return ws
            reader, writer, _ = await connect(port, 'sill/1', identity, pin)
            await relay(ws, reader, writer)
        except (OSError, ValueError, TimeoutError, asyncio.IncompleteReadError) as error:
            print(f'Session ended: {type(error).__name__}', file=sys.stderr)
            await ws.close(code=1011, message=b'Sill connection ended; check pairing and Remote Access')
        finally:
            if writer:
                writer.close()
        return ws

    app = web.Application()
    app.router.add_get('/session', session)
    app.router.add_get('/{asset:.*}', asset)
    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sill-port', type=int, default=7455)
    parser.add_argument('--pair', action='store_true')
    parser.add_argument('--origin', help='HTTPS origin printed by tailscale serve')
    args = parser.parse_args()
    os.umask(0o077)
    identity = ensure_identity(IDENTITY)
    pin_file = IDENTITY / 'host.pin'
    if args.pair:
        code = getpass.getpass('12-digit code shown by Sill on this Mac: ').replace(' ', '')
        if not re.fullmatch('[0-9]{12}', code) or damm(code):
            parser.error('Invalid pairing code')
        pin = asyncio.run(pair(args.sill_port, identity, code))
        temp = pin_file.with_suffix('.tmp')
        temp.write_text(b64u(pin))
        temp.replace(pin_file)
        print('Paired with Sill.')
        return
    if not pin_file.exists():
        parser.error('Pair this bridge first with --pair')
    if not re.fullmatch(r'https://[a-z0-9.-]+\.ts\.net(?::[0-9]+)?', args.origin or ''):
        parser.error('Supply the HTTPS tailnet origin without a path')
    pin = b64u_decode(pin_file.read_text())
    if len(pin) != 32:
        parser.error('Invalid host pin; pair again')
    token = secrets.token_urlsafe(32)
    print(f'Open this private link in Chrome: {args.origin}/#{token}', flush=True)
    web.run_app(application(args.origin, token, args.sill_port, identity, pin),
                host='127.0.0.1', port=8745, access_log=None)


if __name__ == '__main__':
    main()
