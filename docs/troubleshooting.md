# Troubleshooting

**The TV is not found.** Turn it on and check that it is on the same network. In macOS, look at **System Settings > Privacy & Security > Local Network**. If your network is larger than 254 addresses, start the server with `TV_IP=<address>`.

**No Allow popup.** On the TV, open **Settings > General > External Device Manager > Device Connection Manager**. Set **Access Notification** to **First Time Only**, and check that the Mac is not denied in **Device List**.

**The TV cannot be turned on from the app.** This uses Wake-on-LAN, which not every TV or network supports. It has not been confirmed on the test TV.

**A video does not start.** Check that ffmpeg is installed. The TV may also show its own Allow popup for media the first time.

**Subtitles do not show.** Check that **Subtitles** in the playback bar is not set to Off. Picture-based subtitles are not supported.

**Sound plays on both the Mac and the TV.** Share a browser tab instead of a window or the whole screen. Chrome can only mute a shared tab.

**A live channel does not open.** The channel may be off the air, or blocked from your connection. Try again with your VPN switched on or off.

**YouTube links fail.** YouTube often refuses downloads. Open the video in Chrome and share that tab.

**A guest sees "Your connection is not private".** This is expected when they share their screen. They choose **Advanced**, then **Proceed**. If the Mac gets a new address, the warning appears once more.

**A phone cannot open the address.** It must be on the same Wi-Fi, not a guest network, and a VPN on the phone may block local addresses.

The Mac app writes its log to `~/Library/Logs/TV Remote.log`.
