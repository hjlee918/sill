# Use Sill from Chrome over Tailscale

Run this companion on the Mac mini alongside Sill for Mac. It pairs as **Sill Browser**, connects to Sill over pinned TLS, and serves a browser viewer through Tailscale Serve. Chrome on the MacBook needs hardware-accelerated HEVC Main decoding. Use the same tailnet on both Macs.

## Mac mini setup

1. Open Sill, allow Screen Recording and Accessibility, and enable **Remote Access**. Leave internet access via port forwarding off. The bridge uses Sill's remote port (7455 by default).
2. From the fork's checkout, install the bridge with Python 3.11 or newer (substitute your Python executable if needed).

   ```sh
   cd Browser
   python3 -m venv .venv
   .venv/bin/python -m pip install -r requirements.txt
   ```

3. In the Sill menu, click **Pair iPhone or iPad…**. With that window open, run the command below and type the 12 digits at its prompt. If you changed Sill's remote port, append `--sill-port YOUR_PORT` to both bridge commands.

   ```sh
   .venv/bin/python bridge.py --pair
   ```

4. In Terminal on the mini, enable a private HTTPS endpoint on an unused Tailscale Serve port. This example uses 8443. Follow the Tailscale prompt if HTTPS needs enabling for your tailnet.

   ```sh
   tailscale serve --bg --https=8443 http://127.0.0.1:8745
   ```

5. Use the exact HTTPS origin printed by Serve, including its port and omitting the trailing slash. Replace the example hostname.

   ```sh
   .venv/bin/python bridge.py --origin https://mini.example.ts.net:8443
   ```

6. Keep the bridge running and the mini awake. On the MacBook, connect to Tailscale and open the **full private link** printed by the bridge in Chrome. Click **Connect**, choose Desktop or a window, and click the picture for keyboard control. Use **Send text** for composed text such as Korean. Anyone with tailnet reachability and the private link can use the paired bridge. Share it only with the intended viewer. Restarting the bridge rotates the link.

## Controls and limits

In Chrome on a MacBook, place the pointer over the picture and pinch the trackpad with two fingers to zoom from 1× to 5× around that point. While zoomed in, slide two fingers to pan. Pinch back to 1× to scroll the remote app again. Zoom affects only this browser.

The viewer supports live HEVC video, source selection, clicking, right-clicking, dragging, scrolling, common physical keys and modifier shortcuts. Chrome and macOS reserve some shortcuts. The browser and native devices share Sill's active source. Audio, clipboard synchronization, mobile gestures and unlocking a locked Mac are outside this version. If the host locks, the viewer clears the picture and waits for unlock. If Chrome reports unsupported HEVC, enable graphics acceleration in Chrome settings and relaunch Chrome. Actual decoder support depends on the Mac and Chrome build.

To disconnect, use **Disconnect**. To stop serving, stop the bridge with Ctrl-C and run `tailscale serve --https=8443 off` if you used the example Serve port. To revoke the bridge's paired identity, remove **Sill Browser** in Sill's Devices settings. Its local certificate, private key, and host pin live in `~/Library/Application Support/Sill Browser`.

## Check the bridge

From this directory run `.venv/bin/python -m unittest -v`. The tests exercise a TLS host fixture and the browser-facing WebSocket. For a real-device check, pair with the mini, switch between Desktop and a window in Chrome, type in a text editor, drag and scroll, disconnect, and reconnect.
