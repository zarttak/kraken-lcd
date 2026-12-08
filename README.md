# kraken-lcd

CPU and GPU temperatures over your own image on an **NZXT Kraken LCD**, on Linux — no NZXT CAM, no Windows.

The script renders a 640×640 frame (CPU temp on top, your image in the middle, GPU temp below) and pushes it to the cooler through [CoolerControl](https://gitlab.com/coolercontrol/coolercontrol)'s REST API. It only re-uploads when a temperature actually changes, so it doesn't hammer the USB bus.

Tested on an NZXT Kraken 2023 Elite with CachyOS (KDE Plasma) and an AMD Ryzen 7950X3D, with both an NVIDIA RTX 3080 Ti and an AMD Radeon RX 9070 XT.

## Requirements

- [CoolerControl](https://docs.coolercontrol.org/) installed and running (its daemon listens on `http://localhost:11987` by default)
- An access token from CoolerControl **with write access**
- Python 3 with Pillow
- CPU temp: an AMD (`k10temp` / `zenpower`) or Intel (`coretemp`) sensor
- GPU temp, detected automatically:
  - **AMD**: read straight from the `amdgpu` driver, nothing extra to install. Shows the junction (hotspot) temperature by default.
  - **NVIDIA**: `nvidia-smi`, which comes with the proprietary driver.
  - A Ryzen CPU's built-in graphics are skipped when a separate graphics card is present, so the right GPU is shown.

## Install

```bash
git clone https://github.com/zarttak/kraken-lcd.git ~/kraken-lcd
cd ~/kraken-lcd
python3 -m venv venv
venv/bin/pip install -r requirements.txt
cp config.ini.example config.ini
```

Put your image in the folder as `background.png` (or point `image =` in `config.ini` at it). A solid-colour background around the artwork is removed automatically when `knockout = yes`.

Save your CoolerControl token where only you can read it:

```bash
mkdir -p ~/.config/kraken-lcd
nano ~/.config/kraken-lcd/token          # paste the token, save
chmod 600 ~/.config/kraken-lcd/token
```

The token can also come from the `CC_TOKEN` environment variable. **Never commit the token** — `.gitignore` keeps `config.ini` and local files out of the repo, and the token lives outside it entirely.

## Try it

Render a single frame to `preview.png` without touching the cooler:

```bash
venv/bin/python3 kraken_lcd.py --preview
```

Run it for real:

```bash
venv/bin/python3 kraken_lcd.py
```

## Start at login

```bash
mkdir -p ~/.config/systemd/user
cp kraken-lcd.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now kraken-lcd.service
journalctl --user -u kraken-lcd -f       # watch the log
```

## Settings (`config.ini`)

| Key | Default | What it does |
|---|---|---|
| `url` | `http://localhost:11987` | CoolerControl daemon address |
| `image` | `~/kraken-lcd/background.png` | Your picture |
| `size` | `640` | LCD resolution in pixels |
| `interval` | `3` | Seconds between temperature checks |
| `brightness` | `80` | LCD brightness, 0–100 |
| `orientation` | `0` | Rotation: 0, 90, 180 or 270 |
| `background` | `#000000` | Background colour |
| `knockout` | `yes` | Remove the image's solid border colour |
| `label_color`, `text_color` | `#d32f2f` | Colours for "CPU"/"GPU" and the numbers |
| `warm_color`, `hot_color` | `#d32f2f` | Number colour at or above `warm_at` / `hot_at` °C |
| `warm_at`, `hot_at` | `70`, `85` | Temperature thresholds |
| `device_match` | `kraken` | Matches the device name in CoolerControl |
| `channel` | *(auto)* | Force a channel name if auto-detection picks the wrong one |
| `gpu_vendor` | `auto` | `auto`, `amd` or `nvidia` |
| `gpu_sensor` | `junction` | AMD only: `junction` (hotspot), `edge` or `mem` |
| `gpu_pci` | *(any)* | AMD only: pin one card by PCI address, e.g. `0000:03:00.0` (see `lspci`) |

## Troubleshooting

- **`Token rejected - it needs Write Access`** — make a new token in CoolerControl with write access.
- **`No CoolerControl device matching 'kraken'`** — check the device name in CoolerControl and set `device_match`.
- **GPU shows `--`** — no GPU sensor was found. On NVIDIA, check that the proprietary driver is loaded and `nvidia-smi` works. On AMD, check that `sensors` lists an `amdgpu` entry. `--preview` prints the temperatures it read.
- **Wrong GPU shown** — set `gpu_vendor`, or on AMD set `gpu_pci` to your card's PCI address.
