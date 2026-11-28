# Use Xupon

Say “Xupon”, wait for the listening indicator, then speak your request. The dashboard shows the partial transcript followed by the final transcript and the reply. In streaming mode you can ask a follow-up during the listening window after playback. To interrupt the current audio while the text finishes, press **Space**. [Keyboard and mouse controls](../reference/controls.md)

## People, calendar and reminders

- **Register a profile.** Ask “Xupon, register me”. Follow the prompts to spell or correct your name, record and approve three speech samples, give your preferences and choose a secret phrase. You can cancel the interview. Local profiles retain the approved WAVs, preferences and a salted verifier for the phrase. The transcript shown in the dashboard and conversation history omits the secret. Speaker Library enrollment is a separate setup step. [Speaker identification](providers.md#connect-elevenlabs)
- **Create an event.** Try “Add lunch on December 25 at 12:30” or “Add lunch tomorrow and a trip next Monday at 9”. A missing time creates an all-day event. Xupon asks for the author when needed and may ask for the registered person's secret to authorize the operation. A batch of up to 50 events commits together. Exact duplicates reuse the existing records.
- **Browse or remove events.** Press **C** or ask “What is on my calendar tomorrow?” To remove an event, give its date and a distinguishing title or time. Multiple matches require clarification. An explicit bulk removal can cover the author's agenda, one day or one month. Events use your installation's time zone and persist across conversation resets. Set `XUPON_HOLIDAY_REGION=BR` to display national Brazilian holidays alongside local events. [Regional settings](../reference/configuration.md)
- **Receive reminders.** Open the personal notification settings by voice or with **N**. Install ntfy on your phone and subscribe to the exact server and topic shown for your profile. The QR code opens the app store. Use **T** to schedule a test in ten minutes. Once the test has arrived, confirm with **Enter** or answer the receipt prompt. Updates and reminders use the verified profile. Anyone who knows a public ntfy topic can subscribe. Notifications include the event title, date and time. [ntfy phone setup](https://docs.ntfy.sh/subscribe/phone/)

The scheduler considers local noon eight, five, three, two and one day before the event. The eight- and five-day reminders require creation more than that many days in advance. Timed events also get a reminder three hours before the start. Only future reminders qualify. Reminders outside the server's scheduling window stay queued locally, so keep Xupon running periodically to send them. Deleting an event cancels queued reminders and requests cancellation of remote schedules. A failed notification delivery leaves the calendar entry intact.

## Weather, research and games

| Request | What to expect |
| --- | --- |
| “Will it rain in Lisbon tomorrow?” | A forecast from Open-Meteo and a dashboard with conditions, daily and hourly data. Ask about today or up to 15 days ahead. Include the region or country for ambiguous city names. A request without a place uses your configured city, or prompts you to supply one. **W** reopens the last forecast. |
| “Search the web for today's news about the mission.” | With research enabled, Xupon sends a public query to its research service. The panel tracks progress and displays sources when available. The research service receives the query, while your voice recording and personal profile stay out of the query payload. |
| “Launch Majora on my PC” or “Open Majora on the TV.” | With game control enabled, Xupon selects one of the games in the installation's media configuration. It can ask for the game or destination. For TV, select the PC and its Desktop in Moonlight, then check picture, sound and controller on the TV. |

Research and games are optional and disabled on a new installation. Open-Meteo uses public geocoding and forecast endpoints. [Optional service setup](providers.md#optional-web-research-and-games) · [Open-Meteo forecast](https://open-meteo.com/en/docs)

## Conversation history and spoken feedback

The short microphone follow-up window and conversation memory have separate lifetimes. By default the first question starts a 60-minute conversation. Each new question while it is active gives it at least 20 minutes from that question. Restarting Xupon can restore unexpired writing history. Say “Start a new conversation” to clear it and its associated research session. For a request such as “And tomorrow?”, the router can consult recent confirmed references. [Conversation settings](../reference/configuration.md)

The dashboard can keep displaying text while speech is still arriving. The optional waiting sounds are prerecorded. To generate missing audio for your selected voice, run `.venv/bin/python scripts/generate-waiting-audio.py`. To prepare the service-failure announcement, run `.venv/bin/python scripts/generate-error-audio.py`. Run these utilities with the voice settings and credentials available to their process. Generation uses your ElevenLabs account. Playing locally saved audio does not require a synthesis request. [Voice and credential setup](providers.md#connect-elevenlabs)

## Where your data goes

Wake detection runs on the device. Live transcription sends captured speech to your selected STT provider. Speaker identification, when enabled, separately sends the captured clip to ElevenLabs. Gemini receives text for routing and writing. Verified personal writing preferences can accompany the writing request. Speech synthesis sends the reply text and performance directions to the configured voice service.

Recordings from collection, personal profiles, calendar events, conversation history and application logs are local installation files. Each enabled external feature sends the data needed for its task, such as a place for a forecast or reminder details for ntfy. Use the public configuration examples when sharing a setup. [Local file locations](../reference/configuration.md#local-files)
