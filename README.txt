BIRD FRAME v5.1
=============
New in v5: a web page for running the frame from a phone or computer at home,
four buttons (Next, Favourite, Skip, Stats), a stats page drawn from BirdNET-Pi,
galleries of favourite and hidden photos, adding your own photos, and adjustable
checks that skip birds cut off by the photo's edge or hidden behind a branch.

THE BUTTONS (Inky Impression 7.3: A-D, GPIO 5, 6, 16, 24)
  A  Next photo   - a different photo of the bird on the frame
  B  Favourite    - marks this photo (a small red star appears); press again to undo
  C  Skip         - hides this photo for good and shows another
  D  Stats        - shows the stats page; press again to go back to the bird
  Change what each one does under Settings > The frame's buttons. The panel needs
  about 30 s per refresh; a press during a refresh is done right after it.

THE WEB PAGE
  On the Pi it starts with the frame, next to BirdNET-Pi's own page:
        http://birdframe.local:8765      (the Pi's hostname, or its IP address)
  Bookmark it or add it to the phone's home screen.
  - Frame:    what's showing, the same four buttons, birds heard recently.
  - Birds:    every species BirdNET-Pi has heard, plus search for any bird. Open one
              to see all its photos; tap one to preview it on the frame, favourite
              or hide it, or show it now. "Add your own photo" uploads one.
  - Photos:   all favourites and all hidden photos, across every bird. Remove from
              either list with one tap; add favourites from any bird's page.
  - Stats:    pick and order what the stats page shows (today's counts, most heard,
              new species, last 7 days, by hour, recent, all-time, newest species),
              the period, how many birds, and when it goes back to the bird.
              Live preview; anything that doesn't fit is listed.
  - Settings: the look, the automatic photo checks, how often favourites appear,
              text, buttons, when the picture changes, quiet hours, ignored sounds.
  The page is open to anyone on the home network. To add a password, set one under
  Settings > Advanced (any user name works).

TRY IT ON YOUR PC (Windows)
  1. Unzip this folder somewhere, e.g. Documents\birdframe
  2. Open a terminal in that folder and run:
        python -m pip install pillow numpy requests onnxruntime
        python studio.py
  3. Your browser opens http://localhost:8765 - the same page the Pi serves, with a
     simulated panel. Use the Birds tab's search; "Show on the frame" draws to the
     Frame tab. Optional: python studio.py --db birds.db (a copy of BirdNET-Pi's
     database) to fill in the list of birds heard.
  The first run downloads a ~5 MB cut-out model into the cache folder.
  Settings are saved to config.json. Copy it, and cache\photo_state.json plus the
  cache\custom folder if you want your favourites, hidden photos and added photos,
  to the Pi.

  Command-line previews:
        python birdframe.py --demo "Cardinalis cardinalis" "Sialia sialis" --count 3
        python birdframe.py --image mybird.jpg --sci "Spinus tristis" --common "American Goldfinch"

ON THE PI
  - Copy the folder to /home/<you>/birdframe
  - pip install -r requirements.txt  (plus the one display driver line for your screen)
  - Set "display" in config.json to "inky" or "waveshare" (or leave "auto")
  - If the picture is upside down on the wall, change "Which way up the frame hangs"
    in Settings > Advanced (or "portrait_rotate" 90 <-> 270) and restart.
  - Buttons: the Inky's own A-D. On a Waveshare HAT, wire push buttons from GPIO 5,
    6, 16 and 24 (pins 29, 31, 36, 18) to GND.
  - Install birdframe.service as described in the build doc. Restart after changing
    an Advanced setting:  sudo systemctl restart birdframe
  - Port 8765 not free? Change "webui_port" in config.json.

Photos come from iNaturalist (research-grade, CC0 / CC BY / CC BY-NC only).
The photographer credit is printed under every picture, as those licences require.
