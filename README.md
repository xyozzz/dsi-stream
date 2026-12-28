# dsi-stream

DSi Homebrew app that allows you to remotely stream and play games from your pc to your ds.

<a href="docs/demo.mp4"><img src="docs/dsi-stream.jpg" alt="DSi Stream running a game, with stream stats on the bottom screen" width="600"></a>

https://github.com/user-attachments/assets/17d90092-7007-40df-9354-ed4a66e738b2

The picture and sound come over Wi-Fi at up to 60 fps, and the DSi acts as an Xbox controller and mouse on the PC.

**[Download the latest version](https://github.com/xyozzz/dsi-stream/releases/latest)**

You need a DSi that can run homebrew in DSi mode (for example with TWiLight Menu++), and a Linux PC on the same home network.

## Setup

1. Put `dsistream.nds` and `dsistream.cfg` on your SD card root (not in a folder). Both are in the `sdcard` folder. To create `dsistream.cfg`, run this once first:
   ```
   python3 server/dsistream.py --setup
   ```
2. Run this on the PC, and pick the screen to share:
   ```
   python3 server/dsistream.py
   ```

Then open `dsistream.nds` on the DSi. It uses the Wi-Fi saved in the DSi's own settings.

The PC needs a C compiler, PipeWire, a desktop with screen sharing, and these packages (Arch names):
`gcc python-evdev python-gobject gst-plugins-base gst-plugins-good gst-plugin-pipewire`

Your user also needs write access to `/dev/uinput`; installing Steam usually sets that up.

If the DSi keeps saying "Waiting", open UDP port 5858 in the firewall **for your home network only**. With ufw, changing the range to match yours:
```
sudo ufw allow from 192.168.0.0/16 to any port 5858 proto udp
```

## Controls

START+SELECT changes what the touch screen does:

| Mode | Touch screen | Buttons |
|---|---|---|
| Touchscreen | Right stick | Xbox controller, D-pad is the left stick |
| Mouse | Moves the mouse, tap to click | L and R are left and right click |
| Roblox | Turns the camera; the pointer stays in the middle | Keyboard and mouse only, see below |

Roblox mode uses these keys:

| DSi | PC | DSi | PC |
|---|---|---|---|
| D-pad | WASD | L | Q |
| B | Space | R | Left click |
| X | E | SELECT + L | Left Shift |
| A | F | SELECT + R | C |
| Y | R | START / SELECT | Esc / Tab |

To change them, start the server with, for example, `--roblox-keys x=g,l=1`.

In Roblox mode, press START or SELECT three times to turn camera buttons on or off: Y and A then turn the camera.

The power button or L+R+START+SELECT closes the app. `python3 server/dsistream.py --help` lists the options.

## Security

- **Never share `dsistream.cfg`.** It holds a random key made on your PC. Whoever has it, and is on your network, can see your screen and control your PC while the server runs. To replace a leaked key, delete `~/.config/dsi-stream/key` and repeat the setup.
- The server only accepts packets signed with that key. Altered or replayed packets are refused.
- **The picture and sound are not encrypted** beyond your Wi-Fi's own encryption. Don't use it on public or shared Wi-Fi.
- Don't forward the port to the internet. The server ignores public addresses.
- Close the server with Ctrl+C when you're done.

## Building

`./build.sh` builds the app; it needs Docker. `tests/` has the checks, and `tests/fake_dsi.py` simulates a DSi.

The app uses [BlocksDS](https://blocksds.skylyrac.net) and a patched [DSWiFi](https://codeberg.org/blocksds/dswifi). The patch is in `client/wifi/dswifi-0.4.2.patch`, and the licences of DSWiFi, lwIP and Mbed TLS are beside it.
