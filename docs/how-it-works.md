# How it works

A small Python server runs on the Mac and serves the dashboard. It talks to the TV in four ways:

| Feature | How |
|---|---|
| Buttons, pointer, typing | Samsung's remote control WebSocket, port 8002, with a token the TV issues after **Allow** |
| Volume, video playback | DLNA (UPnP), port 9197. The TV fetches the video from the Mac |
| Screen sharing, Fast mode | WebRTC from Chrome to a page opened in the TV's browser |
| Screen sharing, normal mode | A live MPEG-TS stream over DLNA, a few seconds behind |

**Files.** `server.py` holds the dashboard server, the TV connection and guest access. `media.py` handles video, subtitles and screen sharing. `index.html` is the whole page. `mac/` is the menu bar app.

**Video.** H.264 and HEVC pictures are passed through untouched. If only the sound is unsupported, ffmpeg converts it to AC-3 as the video plays, with no copy on disk.

**Subtitles.** They are sent to the TV as UTF-8 `.srt`. Files in Windows-1256, common for Persian, are detected and converted. A converted stream always restarts on a keyframe after a jump, so the app finds that keyframe and shifts the subtitles to match.

**Live channels.** The Mac opens the channel first and asks the TV to play only once picture and sound are coming in, because the TV gives up on a slow start.

**Slideshow with music.** The TV plays one thing at a time, so the Mac turns the pictures and songs into a video as it plays. Pictures without music are sent one by one.

**Guest files.** The guest's browser keeps the file and sends one-megabyte pieces as the TV or ffmpeg asks for them, so a large film starts without being uploaded first.

**Guest screen sharing.** Browsers allow it only on encrypted pages. The guest port accepts HTTP and HTTPS on the same address, and the page switches to HTTPS when a guest chooses to share.

## Ports on the Mac

| Port | Open to | When |
|---|---|---|
| 8765 | This Mac only | Always |
| 8766 | The TV only | While the TV is reachable |
| 8767 | Devices with the PIN | Only while guest access is on |
| Random | The TV only | While a video plays |

`TV_PORT`, `TV_GUEST_PORT` and `TV_IP` can be set as environment variables. `TV_IP` skips the search for the TV.
