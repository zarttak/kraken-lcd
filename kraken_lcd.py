#!/usr/bin/env python3
"""
kraken_lcd.py - CPU + GPU temps over a custom image on an NZXT Kraken LCD.

Renders a 640x640 frame (CPU temp on top, your image in the middle,
GPU temp below) and pushes it to the Kraken through CoolerControl's
REST API. Nothing is layered onto the OS; it all lives in ~/kraken-lcd.

Config:  ~/kraken-lcd/config.ini   Token: ~/.config/kraken-lcd/token

GPU temp works with AMD and NVIDIA cards:
  - AMD: read straight from the amdgpu driver (sysfs hwmon), no extra tools.
  - NVIDIA: read with nvidia-smi (comes with the proprietary driver).
Config options:
  gpu_vendor = auto       (auto | amd | nvidia)
  gpu_sensor = junction   (AMD only: junction | edge | mem)
  gpu_pci    =            (AMD only, optional, e.g. 0000:03:00.0 to pin one GPU)
"""
import configparser
import glob
import io
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
import uuid

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

HOME = os.path.expanduser("~")
APP_DIR = os.path.join(HOME, "kraken-lcd")
CONFIG_PATH = os.path.join(APP_DIR, "config.ini")
TOKEN_PATH = os.path.join(HOME, ".config", "kraken-lcd", "token")

DEFAULTS = {
    "url": "http://localhost:11987",
    "image": os.path.join(APP_DIR, "background.png"),
    "size": "640",
    "interval": "3",
    "brightness": "80",
    "orientation": "0",
    "background": "#000000",
    "knockout": "yes",
    "label_color": "#d32f2f",
    "text_color": "#d32f2f",
    "warm_color": "#d32f2f",
    "hot_color": "#d32f2f",
    "warm_at": "70",
    "hot_at": "85",
    "device_match": "kraken",
    "channel": "",
    "gpu_vendor": "auto",
    "gpu_sensor": "junction",
    "gpu_pci": "",
}


def log(msg):
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def load_config():
    cp = configparser.ConfigParser()
    cp["lcd"] = DEFAULTS
    cp.read(CONFIG_PATH)
    return cp["lcd"]


def load_token():
    tok = os.environ.get("CC_TOKEN", "").strip()
    if not tok and os.path.exists(TOKEN_PATH):
        with open(TOKEN_PATH) as f:
            tok = f.read().strip()
    if not tok:
        sys.exit(f"No CoolerControl token. Put it in {TOKEN_PATH}")
    return tok


# ---------- temperatures ----------

def cpu_temp():
    """AMD: k10temp Tctl. Falls back to any coretemp/zenpower sensor."""
    for d in glob.glob("/sys/class/hwmon/hwmon*"):
        try:
            name = open(os.path.join(d, "name")).read().strip()
        except OSError:
            continue
        if name in ("k10temp", "zenpower", "coretemp"):
            try:
                return int(open(os.path.join(d, "temp1_input")).read()) / 1000
            except (OSError, ValueError):
                pass
    return None


def _amdgpu_sensors(pci=""):
    """Yield {label: input_path} for each amdgpu hwmon (optionally one PCI device)."""
    for d in sorted(glob.glob("/sys/class/hwmon/hwmon*")):
        try:
            if open(os.path.join(d, "name")).read().strip() != "amdgpu":
                continue
            if pci and os.path.basename(os.path.realpath(os.path.join(d, "device"))) != pci:
                continue
        except OSError:
            continue
        labels = {}
        for lf in glob.glob(os.path.join(d, "temp*_label")):
            try:
                labels[open(lf).read().strip()] = lf[: -len("_label")] + "_input"
            except OSError:
                pass
        yield labels


def _amd_temp(want, pci=""):
    for labels in _amdgpu_sensors(pci):
        path = labels.get(want)
        if not path:
            continue
        try:
            return int(open(path).read()) / 1000
        except (OSError, ValueError):
            pass
    return None


def _nvidia_temp():
    """First NVIDIA GPU via nvidia-smi (needs the proprietary driver)."""
    if not shutil.which("nvidia-smi"):
        return None
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=temperature.gpu",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5,
        ).stdout.strip().splitlines()
        return float(out[0]) if out else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def gpu_temp(vendor="auto", sensor="junction", pci=""):
    """GPU temperature for AMD or NVIDIA cards.

    vendor = auto | amd | nvidia
    auto order:
      1. AMD discrete card (has the requested sensor, junction by default;
         Ryzen iGPUs only have 'edge', so they are skipped here)
      2. NVIDIA card via nvidia-smi
      3. AMD 'edge' sensor (APU-only systems)
    This way an NVIDIA card is still chosen on a Ryzen with an iGPU.
    """
    vendor = (vendor or "auto").lower()
    if vendor in ("auto", "amd"):
        t = _amd_temp(sensor, pci)
        if t is not None:
            return t
    if vendor in ("auto", "nvidia"):
        t = _nvidia_temp()
        if t is not None:
            return t
    if vendor in ("auto", "amd") and sensor != "edge":
        return _amd_temp("edge", pci)
    return None


# ---------- rendering ----------

def find_font(bold=True):
    names = ["DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf",
             "LiberationSans-Bold.ttf" if bold else "LiberationSans-Regular.ttf"]
    for root in ("/usr/share/fonts", os.path.join(HOME, ".local/share/fonts")):
        for n in names:
            hits = glob.glob(os.path.join(root, "**", n), recursive=True)
            if hits:
                return hits[0]
    try:
        out = subprocess.run(["fc-match", "-f", "%{file}", "sans:bold" if bold else "sans"],
                             capture_output=True, text=True, timeout=5).stdout
        if out:
            return out
    except OSError:
        pass
    return None


def font(path, size):
    if path:
        return ImageFont.truetype(path, size)
    return ImageFont.load_default(size=size)


def hex_rgb(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def knock_out_background(img, tol=20, feather=9):
    """Make the image's solid border color (e.g. white) transparent.

    Only the background region touching the edges is removed, so light
    areas inside the artwork stay put. Edge pixels get a soft alpha so
    the beard doesn't leave a white halo on a dark background.
    """
    rgb = img.convert("RGB")
    w, h = rgb.size
    key = rgb.getpixel((0, 0))
    dist = ImageChops.difference(rgb, Image.new("RGB", rgb.size, key)).convert("L")
    near = dist.point(lambda v: 255 if v <= tol else 0)
    for seed in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1)):
        if near.getpixel(seed) == 255:
            ImageDraw.floodfill(near, seed, 128)
    bg = near.point(lambda v: 255 if v == 128 else 0)
    band = bg.filter(ImageFilter.MaxFilter(feather))
    alpha = Image.new("L", rgb.size, 255)
    alpha.paste(dist.point(lambda v: min(255, v * 3)), mask=band)
    alpha.paste(0, mask=bg)
    alpha = ImageChops.multiply(alpha, img.getchannel("A"))
    out = rgb.copy()
    out.putalpha(alpha)
    return out


class Renderer:
    def __init__(self, cfg):
        self.cfg = cfg
        self.size = int(cfg["size"])
        self.bg = hex_rgb(cfg["background"])
        bold, regular = find_font(True), find_font(False)
        s = self.size
        self.f_value = font(bold, int(s * 0.09))
        self.f_label = self.f_value  # "CPU"/"GPU" same size as the temps
        self.base = self._build_base()

    def _build_base(self):
        s = self.size
        base = Image.new("RGB", (s, s), self.bg)
        img = Image.open(os.path.expanduser(self.cfg["image"])).convert("RGBA")
        if self.cfg.getboolean("knockout"):
            img = knock_out_background(img)
        flat = Image.new("RGBA", img.size, self.bg + (255,))
        flat = Image.alpha_composite(flat, img).convert("RGB")
        # Trim the empty margin around the artwork.
        diff = ImageChops.difference(flat, Image.new("RGB", flat.size, self.bg))
        box = diff.convert("L").point(lambda v: 255 if v > 30 else 0).getbbox()
        if box:
            flat = flat.crop(box)
        # Middle band between the two readouts.
        top, bottom = int(s * 0.245), int(s * 0.755)
        max_h, max_w = bottom - top, int(s * 0.62)
        scale = min(max_h / flat.height, max_w / flat.width)
        flat = flat.resize((int(flat.width * scale), int(flat.height * scale)),
                           Image.LANCZOS)
        base.paste(flat, ((s - flat.width) // 2, top + (max_h - flat.height) // 2))
        return base

    def _color(self, t):
        if t is None:
            return hex_rgb(self.cfg["label_color"])
        if t >= float(self.cfg["hot_at"]):
            return hex_rgb(self.cfg["hot_color"])
        if t >= float(self.cfg["warm_at"]):
            return hex_rgb(self.cfg["warm_color"])
        return hex_rgb(self.cfg["text_color"])

    def _readout(self, draw, label, t, center_y):
        s = self.size
        value = f"{t:.0f}°C" if t is not None else "--"
        lab_col = hex_rgb(self.cfg["label_color"])
        lw = draw.textlength(label, font=self.f_label)
        vw = draw.textlength(value, font=self.f_value)
        gap = int(s * 0.025)
        x = (s - (lw + gap + vw)) / 2
        draw.text((x, center_y), label, font=self.f_label, fill=lab_col, anchor="lm")
        draw.text((x + lw + gap, center_y), value, font=self.f_value,
                  fill=self._color(t), anchor="lm")

    def frame(self, cpu, gpu):
        im = self.base.copy()
        d = ImageDraw.Draw(im)
        s = self.size
        self._readout(d, "CPU", cpu, int(s * 0.165))
        self._readout(d, "GPU", gpu, int(s * 0.835))
        return im


# ---------- CoolerControl API ----------

class CoolerControl:
    def __init__(self, url, token):
        self.url = url.rstrip("/")
        self.token = token

    def _req(self, method, path, data=None, ctype=None):
        req = urllib.request.Request(self.url + path, data=data, method=method)
        req.add_header("Authorization", f"Bearer {self.token}")
        if ctype:
            req.add_header("Content-Type", ctype)
        with urllib.request.urlopen(req, timeout=20) as r:
            body = r.read()
            return json.loads(body) if body.strip().startswith((b"{", b"[")) else body

    def find_lcd(self, match, channel_override=""):
        data = self._req("GET", "/devices")
        devices = data.get("devices", data) if isinstance(data, dict) else data
        for dev in devices:
            if match.lower() not in str(dev.get("name", "")).lower():
                continue
            if channel_override:
                return dev["uid"], channel_override, dev["name"]
            channels = (dev.get("info") or {}).get("channels") or {}
            for ch_name, ch in channels.items():
                if isinstance(ch, dict) and ch.get("lcd_info"):
                    return dev["uid"], ch_name, dev["name"]
            return dev["uid"], "lcd", dev["name"]
        raise RuntimeError(f"No CoolerControl device matching '{match}'")

    def upload(self, uid, channel, png_bytes, brightness, orientation):
        b = uuid.uuid4().hex
        parts = []
        for k, v in (("mode", "image"), ("brightness", str(brightness)),
                     ("orientation", str(orientation))):
            parts.append(f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
        parts.append(
            f'--{b}\r\nContent-Disposition: form-data; name="images[]"; filename="frame.png"\r\n'
            f"Content-Type: image/png\r\n\r\n".encode() + png_bytes + b"\r\n")
        parts.append(f"--{b}--\r\n".encode())
        self._req("PUT", f"/devices/{uid}/settings/{channel}/lcd/images",
                  b"".join(parts), f"multipart/form-data; boundary={b}")


# ---------- main ----------

def main():
    cfg = load_config()
    renderer = Renderer(cfg)

    def read_gpu():
        return gpu_temp(cfg["gpu_vendor"], cfg["gpu_sensor"], cfg["gpu_pci"])

    if "--preview" in sys.argv:
        out = os.path.join(APP_DIR, "preview.png")
        cpu, gpu = cpu_temp(), read_gpu()
        renderer.frame(cpu, gpu).save(out)
        print(f"CPU {cpu}  GPU {gpu}  ({cfg['gpu_sensor']})")
        print("Wrote", out)
        return

    cc = CoolerControl(cfg["url"], load_token())
    interval = float(cfg["interval"])
    uid = channel = None
    last = None
    while True:
        try:
            if uid is None:
                uid, channel, name = cc.find_lcd(cfg["device_match"], cfg["channel"])
                log(f"Using {name} channel '{channel}'")
            cpu, gpu = cpu_temp(), read_gpu()
            key = (None if cpu is None else round(cpu), None if gpu is None else round(gpu))
            if key != last:  # only touch USB when a number actually changes
                buf = io.BytesIO()
                renderer.frame(cpu, gpu).save(buf, "PNG", optimize=True)
                cc.upload(uid, channel, buf.getvalue(),
                          cfg["brightness"], cfg["orientation"])
                last = key
        except urllib.error.HTTPError as e:
            log(f"API error {e.code}: {e.read()[:300]!r}")
            if e.code in (401, 403):
                log("Token rejected - it needs Write Access.")
            last = None
            time.sleep(10)
        except Exception as e:  # daemon restarting, USB hiccup, etc.
            log(f"Error: {e}")
            uid, last = None, None
            time.sleep(10)
        time.sleep(interval)


if __name__ == "__main__":
    main()
