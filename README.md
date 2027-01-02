# TwoKnock

**Two-step phone alerts for Frigate: a quiet notice first, then a loud one with an AI description.**

This is an independent project. It is not affiliated with or endorsed by Frigate or Pushover.

When [Frigate](https://frigate.video) sees a person, you get two knocks:

1. **A quiet notice right away.** As soon as Frigate reports a person, you get a silent notification with a snapshot.
2. **A loud alert with an AI description.** When the description is ready ("A person in a red top walks up the driveway."), a second notification makes a sound. If the AI is late or broken, a plain loud alert goes out instead, so a slow model never means a missed sound.

The AI part is optional. Without it you get one loud alert with a snapshot.

Want it the other way round? The **launcher**, a small settings page, lets you choose loud, silent or off for each kind of alert and each camera.

> **Please read this first**
>
> - This is a hobby project, **not a security system** and not a substitute for an alarm. Alerts can be late or missing: Frigate, your network, your phone, Pushover or this program can fail.
> - **AI descriptions can be wrong.** They can miss a person, describe the wrong thing or make something up. Look at the picture.
> - **Snapshots leave your home.** Every alert, with its picture and text, goes through [Pushover](https://pushover.net), an outside service. If you point the AI part at a cloud model, pictures go there too.
> - Tell the people you live with, and follow the rules about cameras where you live.

## Use your own AI

You need a program that runs an AI model at home. [Ollama](https://ollama.com/download) and [LM Studio](https://lmstudio.ai) are two free ones. Install one and download a model in it. Any other server that speaks the OpenAI-style language works too; that one is called **Custom Server** here.
Here the model has to be able to look at pictures. Such models often have "vision" or "VL" in their name.

1. Set up the alerts first, with the [launcher](#choose-what-is-loud-the-launcher-optional) on.
2. Open the launcher page and press **Connect your AI**. TwoKnock looks for AI programs on the computer it runs on.
3. Pick a model. TwoKnock shows it two drawn pictures, to make sure it can really see.
4. Press **Set it up in Frigate**. TwoKnock adds the needed settings to Frigate and restarts it.

There is no file to edit for this part. The descriptions begin with the next person Frigate sees. In LM Studio, switch on the server in the **Developer** tab first. If your AI runs on another computer at home, press **Custom Server** and type its address. More about it is under [Set up the AI descriptions](#set-up-the-ai-descriptions-optional).

**This is new.** I tested it with pretend AI programs, and an earlier build of the Frigate button with a real Frigate 0.18.4. I have not yet tried it with a real Ollama or LM Studio, or on a real phone. If it doesn't work for you, [set it up by hand](#by-hand) and please open an issue.

The same AI can serve [PorchLeaf](https://github.com/Myka-ai-dev/PorchLeaf#use-your-own-ai) (the dashboard with chat) and [LookupLantern](https://github.com/Myka-ai-dev/LookupLantern#use-your-own-ai) (web lookup).

## What is in here

| File | What it does |
| --- | --- |
| `alerts.py` | Watches Frigate and sends the alerts. Python only, nothing to install. |
| `describe.py` | Optional. Makes the AI descriptions with a vision model of your choice. |
| `launcher.py`, `launcher.html` | Optional. The page that sets what is loud, silent or off. |
| `connect.py`, `network.py` | Connect an AI from that page, and only at home. |
| `common.py` | Settings and checks that both use. |
| `settings.env.example` | Example settings with invented camera names. |
| `examples/` | The Frigate settings for the AI part, and two systemd service files. |
| `tests/` | Tests that use fake servers on your own machine. |

## How this differs from what Frigate already does

Frigate has a lot of this built in. Try that first; it may be all you need. According to the Frigate 0.18.4 documentation:

- **[Notifications](https://docs.frigate.video/configuration/notifications/)**: Frigate sends alerts to browsers and to its web app on your phone. They need a secure (https) address and a registered device, and only Chrome shows pictures in them.
- **[Review summaries](https://docs.frigate.video/configuration/genai/genai_review/)**: Frigate can have an AI write a title and short summary of an alert. They are requested when the activity has ended, and Frigate's own notifications show them.
- **[Object descriptions](https://docs.frigate.video/configuration/genai/genai_objects/)**: Frigate can have an AI describe each tracked object, from pictures of its `detect` stream or one snapshot. The AI part here plugs into this feature.

What this project does differently:

- It uses Pushover, so Frigate does not have to be reachable from outside your home.
- One quiet notice, then one loud alert, with a loud fallback after a set time.
- The description is asked for early, while the person is still there, and uses pictures from the full-size camera stream, cut out around the person and following them as they move.
- The prompt asks for one short, plain sentence and tells the model to leave out what it can't see. If the person is small in the picture, the model is first asked whether there is a person at all.

Other projects send Frigate alerts to phones too, some with AI text, for example [frigate-notify-plus](https://github.com/izerok/frigate-notify-plus) and [frigate-notifications](https://github.com/ConnorsApps/frigate-notifications). Compare them before you choose.

## What you need

- Frigate. This was used with version **0.18.4** only. Recording and snapshots must be on (without recording Frigate makes no alerts), and people must count as *alerts* in Frigate's review settings.
- Python 3.9 or newer (tested with 3.14 on Linux only).
- A Pushover account, its phone app, and an application token from their site.
- For the AI part: Pillow (on Debian and Ubuntu: `sudo apt install python3-pil`, or see `requirements.txt`), and a server with a vision model that speaks the OpenAI chat format (`/v1/chat/completions` with pictures). Many local model servers do.

The programs use Frigate's port 5000 and, for the AI part, go2rtc's port 1984. **Neither asks for a password.** Keep both reachable from the same machine only, never from the internet.

## Set up the alerts

```sh
cp settings.env.example settings.env
mkdir -m 700 secrets
# put your Pushover application token in secrets/pushover_token and your user key in secrets/pushover_user
chmod 600 settings.env secrets/*

set -a; . ./settings.env; set +a
python3 alerts.py --test     # sends one real test alert, with a recent snapshot if there is one
python3 alerts.py            # runs until you stop it
```

On its very first start, TwoKnock may also alert about people seen in the last 5 minutes.

To keep it running, see `examples/twoknock-alerts.service`. It runs as its own user with few rights.

## Choose what is loud: the launcher (optional)

Set `ALERT_PAGE=1`, restart `alerts.py` and open `http://127.0.0.1:8095` on the same machine. You can choose:

- **Loud, silent or off** for four kinds of alert: the first notice, the AI description, a camera that stops and a camera that is back
- the same for all cameras, or different for one camera
- how long to wait for the AI description
- quiet hours, when everything arrives silently
- the AI that writes the descriptions

A choice counts within seconds, without a restart. Choices are saved in the `state` folder and win over `settings.env`. Delete `choices.json` there and restart to go back. The page tells you when your choices leave a camera without any sound for a person.

**To open it from your phone**, set `ALERT_PAGE_HOST` to an address of this machine and `ALERT_PAGE_KEY` to a long password. The browser asks for it; any user name is fine. It travels unencrypted, so use it on a network you trust, or put the page behind something that adds https. Never open it to the internet.

## Set up the AI descriptions (optional)

### With buttons

The steps are under [Use your own AI](#use-your-own-ai). Good to know:

- It looks at four places on its own computer: ports 11434 (Ollama), 1234 (LM Studio), 8080 and 8090 (llama.cpp and others). It never searches your network, and it only connects an AI at home.
- `alerts.py` then starts and stops `describe.py` by itself. You don't need a second program or service.
- **Nothing gets quieter too early.** Until Frigate has really received a first description, you keep getting one loud alert. After that, the first notice is silent and the description is loud. A camera that you had set to silent or off stays that way. If the AI part stops working, the plain alert is the loud one again.
- **The Frigate button** first checks that Frigate can reach TwoKnock. Then it adds the `genai` and `objects` parts of `examples/frigate.yml` and restarts Frigate the way Frigate's own Restart button does. In Docker, Frigate only comes back by itself if its container has a restart policy. If there is anything about `genai` in Frigate's settings already, review summaries and switched-off parts included, TwoKnock leaves them alone and you do that part by hand.
- **Keep the model loaded.** Ollama unloads a model after 5 quiet minutes, and then a description can come too late. Starting it with `OLLAMA_KEEP_ALIVE=-1` prevents that.
- **Disconnect** stops `describe.py` and gives you one loud alert again. The settings stay in Frigate. They do no harm, and a next AI can use them.
- The address, the model and the key are in `ai.json` in the `state` folder, which only the user who runs TwoKnock can read. The page never shows the key.
- `VISION_URL` or `ALERT_AI=1` in the settings always wins. The page then says so and changes nothing.

### By hand

1. Start your vision model server.
2. In `settings.env`, set `VISION_URL` (up to and including `/v1`), `VISION_MODEL` and `ALERT_AI=1`.
3. Install Pillow (`python3 -m pip install -r requirements.txt`, best in a virtual environment) and start the service: `python3 describe.py`
4. Merge the settings in `examples/frigate.yml` into Frigate's config and restart Frigate.
5. Restart `alerts.py`.

Good to know:

- **Ask early.** `after_significant_updates` makes Frigate ask while the person is still there. A smaller number asks sooner, with less to see. If Frigate asks more than 30 seconds after the event started, only Frigate's own small pictures are used.
- **Keep the `prompt` line.** It tells `describe.py` which event Frigate is asking about. Without it, the event is guessed from the time, and when two events could be meant only Frigate's own small pictures are used.
- **Early texts can disappear in Frigate.** When a description arrives while the person is still moving, Frigate's next update of that event writes over it. So `alerts.py` also asks `describe.py` for it directly. That needs the `prompt` line too. In Frigate itself the text may be missing.
- **Frigate in Docker.** Inside a container, `127.0.0.1` is the container itself. Either give Frigate host networking, or let `describe.py` listen on an address the container can reach. That needs `DESCRIBE_HOST` and `DESCRIBE_KEY`, and a firewall rule that lets only Frigate in is wise.
- **Stream names.** Sharp pictures come from the go2rtc stream with the same name as the camera. If yours differ, set `GO2RTC_STREAMS`.
- **Leave Frigate's review summaries off** when `describe.py` is its description provider. They use the same provider role, and `describe.py` refuses them.
- The rest of Frigate's prompt is not used. The prompt is in `describe.py`. It is English, and so are the checks on the answer, so descriptions in another language need code changes.
- If the model fails, `describe.py` gives Frigate an error instead of a made-up text, and the loud plain alert goes out.
- One description never takes longer than 110 seconds in total, because Frigate itself stops waiting after 120.

## All settings

Settings are environment variables. `1` means on and `0` means off. A wrong value stops the program with a message instead of being ignored.

### Both programs

| Setting | Default | Meaning |
| --- | --- | --- |
| `FRIGATE_URL` | `http://127.0.0.1:5000` | Where Frigate's API is. |
| `ALERT_CONTROL_URL` | off | Optional pause, mute and privacy feed; see below. |

### Alerts

| Setting | Default | Meaning |
| --- | --- | --- |
| `PUSHOVER_TOKEN` or `PUSHOVER_TOKEN_FILE` | needed | Your Pushover application token, or a file that holds it. |
| `PUSHOVER_USER` or `PUSHOVER_USER_FILE` | needed | Your Pushover user key, or a file that holds it. |
| `ALERT_AI` | `0` | `1`: quiet notice first, loud description after it. `0`: one loud alert. |
| `ALERT_AI_WAIT_SECONDS` | `90` | How long to wait for the description before the loud plain alert (10 to 1200). A description that comes up to 5 minutes later still follows, silently. |
| `ALERT_PAGE` | `0` | `1`: turn on the launcher page. |
| `ALERT_PAGE_HOST`, `ALERT_PAGE_PORT` | `127.0.0.1`, `8095` | Where the page listens. Anything but this machine needs `ALERT_PAGE_KEY`. |
| `ALERT_PAGE_KEY` or `ALERT_PAGE_KEY_FILE` | none | Password for the page, at least 12 characters. |
| `ALERT_DESCRIBE_URL` | `http://127.0.0.1:11436` | Where `alerts.py` finds `describe.py` (with your `DESCRIBE_PORT`). Set it to nothing if something else writes the descriptions. |
| `ALERT_TIME_ZONE` | `UTC` | For the time in alerts and for quiet hours, such as `Europe/London`. |
| `ALERT_TIME_FORMAT` | `%H:%M` | How the time looks. `%I:%M %p` gives 09:30 PM. |
| `ALERT_LABELS` | `person` | Frigate labels that alert, with commas. The AI part only describes people. |
| `ALERT_COOLDOWN_SECONDS` | `120` | Seconds to wait between alerts on the same camera. Set to `0` to disable. |
| `ALERT_QUIET_HOURS` | off | Such as `22:00-07:00`. Alerts still arrive, without a sound. |
| `ALERT_MUTED_CAMERAS` | none | Cameras that never alert, with commas. |
| `ALERT_REQUIRE_ZONE` | `0` | `1`: a camera that has zones in Frigate only alerts when the person was in one of them. |
| `CAMERA_OFFLINE_SECONDS` | `180` | Say so when a camera sends no video for this long. `0`: never. |
| `ALERT_POLL_SECONDS` | `1` | How often to ask Frigate for news. |
| `ALERT_LINK_URL` | none | A link that opens from the alert. |
| `ALERT_LINK_TITLE` | `Open Frigate` | The text of that link. |
| `ALERT_TITLE`, `ALERT_TEXT` | `{what} at {camera}`, `{time}{names}` | Words of the plain alert. |
| `ALERT_AI_TITLE`, `ALERT_AI_TEXT` | `{what} at {camera} · AI`, `{time} · AI: {description}` | Words of the alert with a description. |
| `ALERT_OFFLINE_TITLE`, `ALERT_OFFLINE_TEXT` | `{camera} is offline`, `No video for a few minutes. Check its power and network.` | Words when a camera stops. |
| `ALERT_ONLINE_TITLE`, `ALERT_ONLINE_TEXT` | `{camera} is back online`, `Video is coming in again.` | Words when it is back. |

**How cooldown works.** Suppose a second visit starts a minute after an alert. With the default two-minute cooldown, TwoKnock waits another minute. If Frigate still tracks a matching object in that review, TwoKnock sends one new alert using an active detection. The usual label, zone and privacy settings still apply. A visit that ended during cooldown stays silent. A long visit that already triggered an alert does not get repeated reminders.

`{names}` is filled when Frigate recognised someone. In `settings.env`, put quotes around values with spaces.

The record of sent alerts is kept in the folder `state`, or in systemd's own folder for the service.

### AI descriptions

| Setting | Default | Meaning |
| --- | --- | --- |
| `VISION_URL` | needed | Your model server, up to and including `/v1`. |
| `VISION_MODEL` | needed | The model's name on that server. |
| `VISION_KEY` or `VISION_KEY_FILE` | none | The key for that server, if it wants one. |
| `VISION_TIMEOUT_SECONDS` | `35` | Time limit for one question (5 to 110). One event can take more than one question. |
| `VISION_EXTRA_BODY` | `{}` | Extra fields for the request, as JSON. Useful to turn off a model's thinking, or to change `max_tokens`. |
| `GO2RTC_URL` | `http://127.0.0.1:1984` | Where the full-size pictures come from. |
| `GO2RTC_STREAMS` | none | `camera:stream` pairs with commas, for streams with another name than the camera. |
| `PICTURE_COUNT` | `3` | Sharp pictures per event, 1.25 seconds apart (0 to 6). `0`: only Frigate's own pictures. |
| `PERSON_CHECK` | `1` | Ask first whether there is a person when they are small in the picture. |
| `CAMERA_HORIZONS` | none | `camera:height` pairs with commas; see below. |
| `DESCRIBE_HOST` | `127.0.0.1` | Address to listen on. Anything but this machine needs `DESCRIBE_KEY`. |
| `DESCRIBE_PORT` | `11436` | Port to listen on. |
| `DESCRIBE_KEY` or `DESCRIBE_KEY_FILE` | none | Key that Frigate and `alerts.py` must send, at least 24 characters. |

**Camera horizons.** On a camera that looks along a path, people get smaller as they walk away. The horizon is the height in the picture where the feet of someone very far away would be: `0` is the top, `1` the bottom. With `driveway:0.12` the cutout shrinks and grows with the person. Without it the cutout keeps one size, which is fine for most cameras.

## Pausing, muting and privacy

**A camera that is turned off in Frigate never alerts**, with or without the feed. The programs ask Frigate each time. Until Frigate has said once which cameras are on, no alert goes out.

If you have a dashboard or script of your own, you can also offer a small feed and set `ALERT_CONTROL_URL` to it. It must answer with exactly these three fields:

```json
{"paused_until": 0, "muted": ["garage"], "privacy": ["porch"]}
```

`paused_until` is a Unix time in seconds; no alerts go out before it. `muted` cameras send no alerts. `privacy` cameras send no alerts, and no sharp pictures are taken from them for the AI. That is checked before every sharp picture. If it changes on the way, the ones already taken are not used. The feed is asked without a password, so keep it on the same machine.

When a pause or mute ends, a visit that ended less than 5 minutes ago still sends its alert. A visit during privacy is never sent, also not afterwards.

When the feed is set but **can't be reached**, the program is careful:

- If the feed was **never read** (first start, or the saved copy is damaged), **no alerts go out** until it answers.
- If it was read before, the last known pause, mute and privacy settings stay in force, also after a restart. Alerts wait up to 60 seconds for the feed. After that they go out by those settings, but only for cameras that Frigate itself has just said are on.
- `describe.py` takes no sharp pictures while it can't read the feed. The pictures that Frigate itself sent are still described.

So a broken feed can cost you alerts. Leave it off if you don't need it.

## Keeping it safe

- Keys come from environment variables or files, and are never logged. Alert texts and descriptions are not logged either. `describe.py` keeps its descriptions in memory for an hour. Camera names and times are.
- `describe.py` listens on your own machine only. It won't start on another address without a key.
- It refuses to send pictures over plain `http://` to a public internet address, and warns for other addresses outside this machine. It does not follow redirects, so a model server can't pass your pictures or key on that way.
- It takes only pictures sent inside the request. It never fetches a picture from an address in a request.
- `DESCRIBE_KEY` travels unencrypted. Use it on a network you trust.
- Anyone who can open the launcher page can change the alerts, connect an AI and add the AI settings to Frigate. That is why it is only open on its own machine, or needs a password.
- `.gitignore` leaves out settings, keys, saved state and pictures. Still look at what you commit.

## Tests

```sh
python3 -m unittest discover -s tests -v
```

They need Pillow. They use made-up pictures and fake servers on `127.0.0.1`, and send nothing anywhere.

## What has not been tested

This is a cleaned-up copy of alerts that run in one home. The tests pass, and it was run with a real Frigate 0.18.4 that watched a stock video of people walking. Pushover and the AI model were stand-ins in that run. The buttons that connect an AI and set up Frigate were tried with a real Frigate 0.18.4 too, also with a pretend AI. Not tested at all:

- the **Connect your AI** button with a real Ollama, LM Studio or llama.cpp
- this copy with the real Pushover service, a real vision model or a real camera
- other Frigate versions than 0.18.4, and other cameras and layouts
- Windows, macOS, other Python versions than 3.14, and running it inside Docker
- how well descriptions work with other models, at night, or for labels other than `person`
- the systemd files on a live system (only their syntax was checked)
- a vision server in the cloud

Part of a home AI called Myka. [How Myka fits together](https://github.com/Myka-ai-dev/myka) shows the whole setup.

## License

[MIT](LICENSE)
