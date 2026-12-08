// Copy to secrets.h (not committed) and fill in. The device key is printed once by
// `flask --app app add-device <id>` or the Admin page.
#pragma once

#define WIFI_SSID     "fuelsense-lab"
#define WIFI_PASSWORD "change-me"

// The laptop running `python run.py` on the local network (no internet needed)
#define SERVER_URL    "http://192.168.4.2:5000"

#define DEVICE_ID     "node-01"
#define DEVICE_KEY    "paste-the-key-here"
