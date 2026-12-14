# Mayday context (browser extension)

Chrome / Edge, Manifest V3. Reports the page you open to your **local** Mayday so it can tell what you are doing
(comparing flights, looking at a receipt...). Mayday keeps the domain and the kind of page; the full address and title
stay in memory for 2 hours.

1. `chrome://extensions` -> Developer mode -> **Load unpacked** -> this folder.
2. Open the extension's options: paste the contents of `brain_sensor.token` (repo root), add any sites to never send.
3. In `config.yaml` set `brain.sensors.browser: true` (it is **off** by default), restart the backend.

Incognito is never sent (`"incognito": "not_allowed"`). Health and finance pages keep no topic at all.
