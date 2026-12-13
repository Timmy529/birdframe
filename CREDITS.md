# Credits

birdframe shows no AI-generated birds. Every picture is a photo someone took or a plate someone drew.

## Pictures

The frame downloads each picture when it first needs it and prints the credit under it.
Pictures are changed for the panel: background removed, resized, colours adjusted and reduced to six inks.

- **[Wikipedia](https://www.wikipedia.org/) / [Wikimedia Commons](https://commons.wikimedia.org/)**: photos by
  their contributors, under the free licence named in each credit.
- **[iNaturalist](https://www.inaturalist.org/)**: photos by its observers. Only CC0, CC BY, CC BY-SA, CC BY-NC and
  CC BY-NC-SA photos are used. Some are for non-commercial use only.
- **Old bird prints**: cut out and restored by the
  [Fugleramme](https://github.com/arnegiacomo/fugleramme) project's "classic" style, offered under
  [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/). Its rules allow only real plates and conventional
  retouching; at most a small patch of damage may be filled by a generative tool, and that must be disclosed. Artists
  and scans are listed in its
  [attribution file](https://github.com/arnegiacomo/fugleramme/blob/main/assets/artwork/classic/ATTRIBUTION.md).
- **John James Audubon, *Birds of America***: scans courtesy of the
  [John James Audubon Center at Mill Grove, Montgomery County Audubon Collection, and Zebra Publishing](https://www.audubon.org/art/birds-of-america).

## Code and data

- **Collage placing** in `collage.py` is adapted from [Fugleramme](https://github.com/arnegiacomo/fugleramme),
  MIT License, Copyright (c) 2026 Arne Giacomo Munthe-Kaas. The licence text is in that file.
- **Bird detections** come from your own [BirdNET-Pi](https://github.com/Nachtzuster/BirdNET-Pi); BirdNET is by the
  K. Lisa Yang Center for Conservation Bioacoustics at the Cornell Lab of Ornithology and Chemnitz University of Technology.
- **Background removal** uses the small [U²-Net](https://github.com/xuebinqin/U-2-Net) model (u2netp, Apache License 2.0).
  It only finds the bird's outline; it draws nothing.
- **Fonts**: see `fonts/FONTS-LICENSE.txt`.
