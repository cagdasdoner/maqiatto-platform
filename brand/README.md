# Brand

The "Rising steam" logo: a coffee cup whose steam fans out into three messages (one publish, many
subscribers). The website uses the same mark in `app/views/partials/logo.pug` and `app/public/favicon.*`.

| File | Use | Size |
|---|---|---|
| `avatar-light.png`, `avatar-dark.png` | Profile picture (Twitter, Patreon); safe in a circle crop | 1024×1024 |
| `twitter-header-light.png`, `twitter-header-dark.png` | Twitter header; content centred, clear of the profile picture at the bottom left | 1500×500 |
| `patreon-cover-light.png`, `patreon-cover-dark.png` | Patreon cover; content raised, clear of the profile picture at the bottom centre | 1600×400 |
| `maqiatto-mark-light.svg`, `maqiatto-mark-dark.svg` | The mark alone, any size | vector |

Colours: brew `#8F4E12` / `#F0B27A` (dark), accent `#1A64C8` / `#5AA9FF` (dark). Fonts: Space Grotesk 700
for the wordmark, Inter for the tagline.

To change the tagline or layout, edit `make.py`, then run `python make.py && ./render.sh` (needs Chrome).
