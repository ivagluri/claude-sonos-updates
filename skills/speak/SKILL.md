---
name: speak
description: Speak short progress updates out loud on a Sonos speaker in the house or on this Mac, for when the user is following along from bed, the couch or their phone, or is near the Mac but not reading the terminal. Use when the user asks for spoken or voice updates, says "talk to me in the bedroom" or "talk to me in the whole house", "tell me on the Sonos when it's done", "talk to me on the Mac", "say it out loud here", changes the room or volume, says "stop talking", or invokes /sonos-updates:speak. Off unless asked for in this session.
allowed-tools: Bash("${CLAUDE_SKILL_DIR}/speak.py" *)
argument-hint: "[room, room | everywhere | mac] [volume] | off"
---

# Spoken updates on the Sonos or the Mac

The user isn't reading the screen and doesn't want to keep up with the text. Say out loud what they'd want to hear, and nothing else.

```sh
"${CLAUDE_SKILL_DIR}/speak.py" on ROOM [--volume N]   # this session only; speaks a short confirmation
"${CLAUDE_SKILL_DIR}/speak.py" say "TEXT"
"${CLAUDE_SKILL_DIR}/speak.py" off | status | rooms
```

Write the command exactly like this, by itself (no `cd`, pipes or `$(...)`), so it can match a permission rule and doesn't leave the user with a prompt they aren't there to answer.

## Turning it on
- Use the room the user names. If they named none, ask; there is no default. Never play in a room they didn't name.
- `on mac` plays on this computer, through whatever sound output it is using (its speakers, headphones). No Sonos or network needed. It can join rooms: `on mac, kitchen`. Use it when they ask for the Mac, computer or laptop, or for "here" when they're clearly sitting at it. Never fall back to it because a Sonos room failed; offer it instead.
- Moving around the house: `on everywhere` uses every Sonos speaker that can play clips (not the Mac); `on kitchen, living room` picks several. Only use `everywhere` when they ask for the whole house, since it includes bedrooms. If they're vacuuming or it's noisy, start around 40.
- Portable speakers (a Roam) drop off the network when asleep, switched off or away from Wi-Fi. `everywhere` includes one whenever it's on, and prints `not reachable` for a speaker that was there in the last week but doesn't answer now. That's normal for a portable one; for others, mention it once on screen. If `on` can't find a room, ask the user to wake it, then try again.
- Volume is for the clip only and starts at 20. "Louder" or "quieter": run `on` again with a new `--volume`, in steps of about 10.
- On the Mac alone, volume is a share of the Mac's own volume and starts at 100, so steps of about 25 are easier to hear. It can't go louder than that: ask the user to turn the Mac up. Together with Sonos rooms, `--volume` only sets the Sonos ones.
- Room names match loosely ("kitchen" finds "Kitchen Speaker"). `rooms` lists them and shows which can't play clips.
- It stays on for this session until `off`. While it's on, a line saying so arrives with each user message.

## When to speak
- **A long job finished:** the result.
- **You need the user:** a question or decision has stopped the work. Speak first, then ask on screen.
- **Something went wrong** or changed the plan, even if you're carrying on.
- **A milestone** in a long job: a step that means something to the user, not every step.

Stay silent for quick back-and-forth replies, routine steps, and news they already have. If two moments fall close together, make it one update. When unsure, skip it. Only the main session speaks, never a subagent.

## What to say
- One to four short sentences, 10 to 15 seconds. The result first, then what's next or what you need.
- Write for the ear: everyday words, rounded numbers, no paths, code, symbols, links or lists. "About twenty percent faster", not "19.7% (p95)".
- If it may be unclear which work you mean, start with the project's name.
- Anyone in the room can hear it. No passwords, keys, or private details; say "the details are on screen".
- Avoid `$`, backticks and double quotes in the text.

> "The build is done, and all but two tests pass. The failures look like an old config file, so I'm fixing that now."
>
> "I need a decision from you. The update wants to delete the old backups. The options are on your screen."

Still write the normal reply on screen; the spoken one is extra.

## How it behaves
- `say` returns when the clip starts, and the clip finishes by itself. Updates from several sessions take turns.
- Clips play over whatever is on (music, AirPlay, TV sound) without stopping it, and leave the speaker's own volume alone. On the Mac, other sound keeps playing at full level underneath.
- After 60 minutes without a message from the user it prints `muted` and plays nothing, in case they're asleep. It resumes when they write. Don't work around it.
- A permission prompt or question that waits more than a few seconds is announced automatically by a hook. Don't announce permission prompts yourself.
- If it prints `not spoken`, carry on with the work. Mention it once on screen; don't keep retrying.
