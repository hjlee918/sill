"""Integration check against a local TLS Sill fixture. Run from Browser with unittest."""
import asyncio
import hashlib
import hmac
import json
import ssl
import tempfile
import unittest
from pathlib import Path

from aiohttp import WSServerHandshakeError
from aiohttp.test_utils import TestClient, TestServer

import bridge


class BrowserSession(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        client = bridge.ensure_identity(Path(self.temp.name) / 'client')
        key, cert, pin = bridge.ensure_identity(Path(self.temp.name) / 'host')
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(cert, key)
        ctx.verify_mode = ssl.CERT_REQUIRED
        ctx.load_verify_locations(client[1])
        ctx.set_alpn_protocols(['sill/1', 'sill-pair/1'])
        self.pin = pin
        self.messages = asyncio.Queue()
        self.connections = 0

        async def host(reader, writer):
            self.connections += 1
            if writer.get_extra_info('ssl_object').selected_alpn_protocol() == 'sill-pair/1':
                try:
                    kind, _, data = await bridge.receive(reader)
                    secret = hashlib.pbkdf2_hmac('sha256', b'123456789012', b'sill-pair-v1' + pin, 600000)
                    expected = hmac.digest(secret, b'sill-pair-v1 device\0' + client[2] + pin, 'sha256')
                    ok = kind == 19 and json.loads(data)['proof'] == bridge.b64u(expected)
                    proof = hmac.digest(secret, b'sill-pair-v1 mac\0' + pin + client[2], 'sha256')
                    writer.write(bridge.packet(20, dict(ok=ok, proof=bridge.b64u(proof), macID=bridge.macid(pin))))
                    await writer.drain()
                finally:
                    writer.close()
                return
            writer.write(bridge.msg(2, b'{"windows":[]}'))
            try:
                while True:
                    kind, _, data = await bridge.receive(reader)
                    await self.messages.put((kind, data))
            except asyncio.IncompleteReadError:
                pass
            finally:
                writer.close()

        self.host = await asyncio.start_server(host, '127.0.0.1', 0, ssl=ctx)
        self.addCleanup(self.host.close)
        self.port = self.host.sockets[0].getsockname()[1]
        self.identity = client
        self.origin = 'https://mini.example.ts.net'
        app = bridge.application(self.origin, 'secret', self.port, client, pin)
        self.browser = TestClient(TestServer(app))
        await self.browser.start_server()
        self.addAsyncCleanup(self.browser.close)

    async def test_pair(self):
        pin = await bridge.pair(self.port, self.identity, '123456789012')
        self.assertEqual(pin, self.pin)

    async def test_access(self):
        with self.assertRaises(WSServerHandshakeError):
            await self.browser.ws_connect('/session', origin='https://other.example')
        ws = await self.browser.ws_connect('/session', origin=self.origin)
        await ws.send_str('wrong')
        self.assertEqual((await ws.receive()).data, 1008)
        self.assertEqual(self.connections, 0)

    async def test_session(self):
        ws = await self.browser.ws_connect('/session', origin=self.origin)
        await ws.send_str('secret')
        self.assertEqual((await ws.receive()).data, b'\x02\x00{"windows":[]}')
        kind, data = await self.messages.get()
        self.assertEqual(kind, 23)
        self.assertEqual(json.loads(data)['protocol'], 1)
        for kind, payload in [(6, {'desktop': {}}), (8, {'text': {'_0': 'hello'}})]:
            await ws.send_json([kind, payload])
            while True:
                received, data = await asyncio.wait_for(self.messages.get(), 2)
                if received != 10:
                    break
            self.assertEqual((received, json.loads(data)), (kind, payload))
        await ws.close()

    async def test_host_pin(self):
        with self.assertRaisesRegex(ValueError, 'identity mismatch'):
            await bridge.connect(self.port, 'sill/1', self.identity, bytes(32))
