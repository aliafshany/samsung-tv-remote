# Privacy and security

- The dashboard answers only on `127.0.0.1` and refuses requests from other websites.
- Guest access is off until you switch it on. Each device signs in with a six-digit PIN. After five wrong PINs, sign-in pauses for a minute.
- Guests cannot open files on the Mac, open dialogs on it, or play links that point to your local network. A guest's own subtitle file is copied to the Mac's cache and removed the next time a file or web link is played.
- Guest screen sharing has its own switch, and is off by default. A guest who shares replaces whatever is on the TV.
- **The guest address opens as plain HTTP.** Someone who can watch traffic on your Wi-Fi could see the PIN. The same address also works with `https://`, which is encrypted but shows a certificate warning, because the Mac makes its own certificate. Use guest access only on networks you trust.
- Pairing details are stored in `~/.config/samsung-tv`, readable only by you. Do not share that folder: it holds the TV's access token.
- The TV's own certificate cannot be verified, so the app accepts whatever certificate the TV presents.

- To continue films, the app keeps the names and positions of the last 200 in `~/.config/samsung-tv/places.json`, on your Mac only.

To forget everything, quit the app, delete `~/.config/samsung-tv`, and remove the Mac from the TV's **Device Connection Manager**.
