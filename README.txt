BIRD FRAME v5.5
===============
New in v5.5: picture sources are a list in your order, with a slider for how often each one is
picked (Settings > What the frame shows). If the one picked doesn't have the bird, the frame
goes down the list. The birds heard lately are kept ready in the background, so the collage
comes up sooner; after a change of sources or colours they are made again by themselves.
And an Update button: Settings > Updates fetches the latest version from GitHub.
New in v5.4.1: blue and green now come out right on the panel (blue was missing, green came out blue).
New in v5.4: each bird has one current picture, the same on its own, in the collage and on the
Collage page.
New in v5.3: Audubon's drawings and other old bird prints as picture sources, and a collage
of all the birds heard lately. Both under Settings > What the frame shows.
Colours are closer to the photo, and iNaturalist's hand-picked species photos come first.
The picture changes only when a bird is heard (even the same one again), or on a timer: see
Settings > When the picture changes. Restarting the frame no longer changes it.
The web page has a live Collage page in full colour. For a tablet or TV, open
http://birdframe.local:8765/#collage-full
New in v5.2: photos from Wikipedia as well as iNaturalist, previews drawn by the phone or
computer looking at the page (next to the original photo), much lighter work for the Pi,
and a Logs page that says what the frame is doing and why it stopped if it crashed.

New in v5: a web page for running the frame from a phone or computer at home,
four buttons (Next, Favourite, Skip, Stats), a stats page drawn from BirdNET-Pi,
galleries of favourite and hidden photos, adding your own photos, and adjustable
checks that skip birds cut off by the photo's edge or hidden behind a branch.

THE BUTTONS (Inky Impression 7.3: A-D, GPIO 5, 6, 16, 24)
  A  Next photo   - a different photo of the bird on the frame
  B  Favourite    - marks this photo (a small red star appears); press again to undo
  C  Skip         - hides this photo for good and shows another
  D  Stats        - shows the stats page; press again to go back to the bird
  Change what each one does under Settings > The frame's buttons; "One bird / collage"
  switches between the last bird heard and the collage. The panel needs
  about 30 s per refresh; a press during a refresh is done right after it.

THE WEB PAGE
  On the Pi it starts with the frame, next to BirdNET-Pi's own page:
        http://birdframe.local:8765      (the Pi's hostname, or its IP address)
  Bookmark it or add it to the phone's home screen.
  - Frame:    what's showing, the same four buttons, birds heard recently.
  - Collage:  all the birds heard lately, in full colour; updates by itself, and a bird hops
              when it's heard. Tap one for its photos. Full screen suits a tablet or TV.
  - Birds:    every species BirdNET-Pi has heard, plus search for any bird. Open one
              to see all its photos; tap one to preview it on the frame, favourite
              or hide it, or show it now. "Add your own photo" uploads one.
  - Photos:   all favourites and all hidden photos, across every bird. Remove from
              either list with one tap; add favourites from any bird's page.
  - Stats:    pick and order what the stats page shows (today's counts, most heard,
              new species, last 7 days, by hour, recent, all-time, newest species),
              the period, how many birds, and when it goes back to the bird.
              Live preview; anything that doesn't fit is listed.
  - Adjust:   how the picture looks, its text, and which photos are skipped by themselves,
              with a live preview next to the original photo.
  - Settings: one bird or a collage (of the last 24 hours or so, or starting over every day at
              a time you choose), photos or old drawings, buttons, how often favourites
              appear, when the picture changes, quiet hours, ignored sounds, password.
              Updates: shows when there's a newer version on GitHub and installs it with one tap.
              It's tested first; if it doesn't keep running, the frame goes back by itself.
  - Logs:     what the frame is doing right now, step by step, with memory use. After a crash
              it shows the last lines before it and the reason, if Linux recorded one.
              "Download the full log" saves it (also in cache/birdframe.log on the Pi).
  The page is open to anyone on the home network. To add a password, set one under
  Settings > This web page (any user name works).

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
  - If the picture is upside down on the wall, change "Which way up"
    in Settings > How the frame hangs (or "portrait_rotate" 90 <-> 270) and restart.
  - Buttons: the Inky's own A-D. On a Waveshare HAT, wire push buttons from GPIO 5,
    6, 16 and 24 (pins 29, 31, 36, 18) to GND.
  - Install birdframe.service as described in the build doc. Restart after changing
    which way up it hangs:  sudo systemctl restart birdframe
  - Publishing a patch (for whoever looks after the code): raise VERSION in birdframe.py and
    push to the main branch on GitHub. Every frame then offers it under Settings > Updates.
    The text shown is the first line of the last commit. birdframe.service isn't updated.
  - Port 8765 not free? Change "webui_port" in config.json.

Pictures come from Wikipedia and iNaturalist (freely licensed photos), or from Audubon's Birds of
America and other 1800s bird books. Choose which under Settings > What the frame shows.
No AI-generated birds: every picture is a photo someone took or a plate someone drew. The one AI
model in here finds the bird's outline, to take the background away; it draws nothing.
The photographer or artist is credited under every picture. Everything reused is in CREDITS.md.
