#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Demo feed for capture.mode = "image_dir".

Writes a new QR PNG (overwriting one file atomically) every few seconds so you
can watch ScreenPass Relay follow it. Payloads are harmless example strings.

    python examples/simulate_cache_feed.py --out runtime/inbox --interval 5
"""
import argparse
import os
import time

import qrcode


def write_png(path, payload):
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=10, border=4)
    qr.add_data(payload)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white").convert("RGB")
    tmp = path + ".tmp.png"
    img.save(tmp, format="PNG")
    os.replace(tmp, path)


def main():
    ap = argparse.ArgumentParser(description="Simulate an app cache directory that receives new QR images.")
    ap.add_argument("--out", default=os.path.join("runtime", "inbox"), help="output directory (default: runtime/inbox)")
    ap.add_argument("--interval", type=float, default=5.0, help="seconds between new codes")
    ap.add_argument("--count", type=int, default=0, help="number of codes to write (0 = unlimited)")
    ap.add_argument("--name", default="demo_qr.png", help="file name inside the output directory")
    args = ap.parse_args()

    os.makedirs(args.out, exist_ok=True)
    path = os.path.join(args.out, args.name)
    n = 0
    print("Writing demo QR codes to %s every %.1fs (Ctrl+C to stop)" % (path, args.interval))
    try:
        while True:
            n += 1
            payload = "https://example.invalid/demo/%d?nonce=%d" % (n, int(time.time() * 1000))
            write_png(path, payload)
            print("[%s] #%d -> %s" % (time.strftime("%H:%M:%S"), n, payload))
            if args.count and n >= args.count:
                break
            time.sleep(max(0.02, args.interval))
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
