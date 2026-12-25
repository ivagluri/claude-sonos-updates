# claude-sonos-updates

A Claude Code plugin that speaks short updates on your Sonos speakers, or on the Mac itself. For when Claude is busy with a long
job and you are on the couch, in bed or vacuuming, and don't want to keep checking a screen.

> "The build is done, and all but two tests pass. The failures look like an old config file, so I'm fixing that now."

Claude speaks when a long job finishes, when it needs you, when something goes wrong, and at real milestones. Not on every
turn. A permission prompt that sits unanswered for a few seconds is announced too. The full text still appears on screen.

## Use

Say it in your own words, or use the command `/sonos-updates:speak bedroom`:

- "Talk to me in the bedroom"
- "Talk to me in the kitchen and living room", or "in the whole house"
- "Talk to me on the Mac", for its own speakers or your headphones
- "Louder", "quieter", "stop talking"

It is off until you ask, and only covers the session you asked in. If you haven't written for an hour it goes quiet, in case
you fell asleep, and starts again with your next message.

Clips play over music, AirPlay or TV sound. What's playing dips and comes back by itself. On the Mac, clips play on top of other
sound without the dip, at the Mac's own volume unless you ask for quieter.

## Requirements

- A Mac. It uses the Mac's own voice.
- For the speakers: Sonos on the S2 system, on the same network as the Mac. S1 speakers, such as the first Play:5, can't play these clips.
- Python 3.9 or later (`python3`). Nothing to install with pip.
- Optional: `ffmpeg`, for smaller mp3 clips. Without it, clips are sent as WAV.

No Sonos login or cloud account is needed.

## Install

```sh
claude plugin marketplace add ivagluri/claude-sonos-updates
claude plugin install sonos-updates@sonos-updates
```

Claude may ask permission before each update, which is no fun from the couch. To allow them all, add this to `permissions.allow`
in `~/.claude/settings.json`, with your own user name:

```json
"Bash(\"/Users/YOU/.claude/plugins/cache/sonos-updates/sonos-updates/0.2.1/skills/speak/speak.py\" *)"
```

The path contains the plugin's version, so it changes when you update.

The voice is the one your Mac uses for plain `say`. To hear it, run `say "Dinner is ready"` in Terminal. It can be a Siri voice
without any setup, even if System Settings shows another one, such as Samantha. If you like what you hear, leave the setting alone.
If it sounds robotic, try picking a Siri voice as the system voice in System Settings > Accessibility > Read & Speak (Spoken Content
on older versions of macOS). Siri voices aren't listed by `say -v '?'`.

It works over SSH too, as long as you are logged in on the Mac itself. Otherwise it uses Samantha.

## Good to know

- **Unofficial.** It uses the local interface that Sonos speakers offer on the network, with a public key that other home
  automation projects use. Sonos could change it at any time. This project is not affiliated with Sonos.
- **Your network.** To find speakers it tries port 1443 on every address in your Mac's local range (the last number of the
  address, 1 to 254). Speakers on another subnet are not found.
- **Clips are briefly on your network.** While a clip plays, the Mac serves it to the speaker over plain HTTP under a random name.
  Claude is told not to say passwords or private details out loud.
- **Portable speakers** have to be awake and on Wi-Fi.
- **Tested in one house,** with a Sonos One, an Amp, a Roam and a SYMFONISK picture frame. Reports from other setups are welcome.
- Settings and the speaker list are kept in `~/.claude/sonos-updates`. Delete that folder after uninstalling.

## Without Claude

```sh
cd skills/speak
./speak.py rooms
./speak.py --session test on kitchen --volume 20   # or: on mac
./speak.py --session test say "Dinner is ready."
./speak.py --session test off
```

## Tests

`python3 tests/test_speak.py` makes no sound and touches no real speaker.

## License

MIT. Written with Claude Code.
