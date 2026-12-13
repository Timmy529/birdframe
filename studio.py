#!/usr/bin/env python3
"""
studio.py - run the bird frame's web page on your PC, with a simulated panel.

    python studio.py                 (opens http://localhost:8765 in your browser)
    python studio.py --db birds.db   (use a copy of BirdNET-Pi's database for the bird list)

Same page the Pi serves: browse and search birds, preview photos on the frame,
favourite, hide or add photos, and tune settings. "Show on the frame" draws to the
simulated panel shown on the Frame tab. Settings are saved to config.json; copy it
(and the cache folder, if you want your favourites and hidden photos) to the Pi.
"""
import argparse
import logging
import threading
import webbrowser

import birdframe as bf
import webui


def main():
    ap = argparse.ArgumentParser(description="Bird frame studio (PC)")
    ap.add_argument("--db", help="path to a copy of BirdNET-Pi's birds.db")
    ap.add_argument("--port", type=int, default=8765)
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    print("Loading (the first run downloads the ~5 MB cut-out model)...")
    cfg = bf.load_config()
    cfg["display"] = "none"                      # simulated panel
    if a.db:
        cfg["db_path"] = a.db
    frame = bf.Frame(cfg)
    webui.start(frame, "127.0.0.1", a.port)
    url = f"http://localhost:{a.port}"
    print(f"Bird frame studio running at {url}  (Ctrl+C to stop)")
    threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try:
        frame.run()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
