# Samsung TV Remote for Mac

Control a Samsung smart TV from your Mac, your phone, or a colleague's computer. Everything stays on your own Wi-Fi: no account and no cloud service.

[راهنمای فارسی](README.fa.md)

![The dashboard](docs/dashboard.png)

## What it does

- **Remote:** arrows, Home, Back, volume, source, power, and a touchpad for the TV's browser
- **Typing:** type into the TV's search boxes from your keyboard, in any language
- **Videos:** drop a file on the page and it plays on the TV. Sound formats the TV cannot play, such as DTS, are converted while the video plays
- **Live TV:** Iranian channels from Telewebion, played on the TV with one click
- **Music:** play a song from the Mac, one at a time
- **Subtitles:** files next to the video, subtitles inside the video, or one you choose
- **Screen sharing:** show a Chrome tab, a window or the whole screen, with almost no delay in Fast mode
- **Phones and other computers:** people on the same Wi-Fi can use the remote, play their own files and show their own screen, after entering a PIN

## Requirements

- macOS 13 or later
- A Samsung TV with Tizen that supports token pairing. Developed and tested on one model only, a 2020 TU7000; others may differ
- [Homebrew](https://brew.sh), Python and ffmpeg
- Google Chrome, for screen sharing only
- Xcode Command Line Tools, to build the Mac app: `xcode-select --install`

## Install

```bash
brew install python ffmpeg yt-dlp
git clone https://github.com/aliafshany/samsung-tv-remote.git
cd samsung-tv-remote
./mac/build.sh --install
```

This puts **TV Remote** in Applications and adds a TV icon to the menu bar. `yt-dlp` is optional and is used for links to video pages.

To run it without the app, double-click `TV Remote.command`, then open <http://127.0.0.1:8765>.

## First connection

1. Turn the TV on. It must be on the same network as the Mac.
2. If macOS asks, allow TV Remote to find devices on the local network.
3. Open the dashboard and click **Reconnect**.
4. Choose **Allow** on the TV with its own remote. You only do this once.

More help: [troubleshooting](docs/troubleshooting.md), [how it works](docs/how-it-works.md), [privacy and security](docs/security.md).

## Phones and other computers

1. On the Mac, open **Phones and other computers** and switch it on.
2. On the other device, open the address shown there.
3. Enter a name and the PIN.

Guests can use the remote, change channels, and play web links and their own videos, songs and subtitles. They cannot open files on your Mac. You can remove any device from the same place.

A guest's file is not copied to the Mac. Their page sends it while it plays, so they need to keep that page open.

To let guests show their screen, also switch on **Let them show their screen on the TV**. It works in Chrome on a computer, not on phones. The first time, their browser warns that the page is not private, because the Mac made its own certificate. They choose **Advanced**, then **Proceed**.

## Live TV channels

The list is in `channels.json`: a name, a name in the local language and an HLS (`.m3u8`) address for each channel. Add any stream you are allowed to watch, then run `./mac/build.sh --install` again. The channels belong to their broadcasters, and an address can change or stop working at any time.

## Known limits

- Playing a file keeps using the Mac, so the Mac has to stay awake.
- Picture-based subtitles (PGS, VobSub) are not supported.
- Some apps on the TV use their own keyboard and ignore typed text.
- Protected video, such as Netflix, usually shows black when you share the screen.

## License

[MIT](LICENSE). The bundled [Vazirmatn](https://github.com/rastikerdar/vazirmatn) font uses the [Open Font License](vazirmatn-OFL.txt). Not affiliated with Samsung or any broadcaster.
