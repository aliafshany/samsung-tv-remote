# Privacy and security

- The dashboard answers only on `127.0.0.1` and refuses requests from other websites.
- Guest access is off until you switch it on. Each device signs in with a six-digit PIN. After five wrong PINs, sign-in pauses for a minute.
- Guests cannot open files on the Mac, open dialogs on it, or play links that point to your local network.
- **Guest traffic is plain HTTP.** Someone who can watch traffic on your Wi-Fi could see the PIN. Use it only on networks you trust, and switch it off elsewhere.
- Pairing details are stored in `~/.config/samsung-tv`, readable only by you. Do not share that folder: it holds the TV's access token.
- The TV's own certificate cannot be verified, so the app accepts whatever certificate the TV presents.

To forget everything, quit the app, delete `~/.config/samsung-tv`, and remove the Mac from the TV's **Device Connection Manager**.
