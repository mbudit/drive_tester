# Motorola HT RSSI Logger

A Windows-native Python/Tkinter desktop app for field-logging RSSI and GPS
data from Motorola HT radios over a USB serial (COM) port.

---

## Features

| Feature | Detail |
|---|---|
| Serial connection | Any COM port, selectable baud rate |
| Auto polling | Configurable interval (default 120 s) |
| Manual sample | One-click immediate RSSI capture |
| Data captured | Timestamp, Type, RSSI (dBm), Lat, Lon, Altitude, GPS Confidence |
| Local storage | SQLite database (`rssi_log.db`) — survives restarts |
| CSV export | One-click export of any session |
| Map view | Interactive HTML map (folium) opened in browser |
| Simulation mode | Test the app without any hardware |
| Portable EXE | Single `.exe` via PyInstaller (no Python needed on target PC) |

---

## Quick Start

### Run from source
```bat
pip install -r requirements.txt
python rssi_logger.py
```

### Build a standalone .exe (Windows)
```bat
build_exe.bat
```
Output: `dist\RSSI_Logger.exe`

---

## Radio Protocol

The app sends ASCII AT-style commands over serial:

| Command | Purpose |
|---|---|
| `AT+RSSI?\r\n` | Request RSSI value |
| `AT+GPS?\r\n` | Request GPS fix |

Expected response formats:
```
+RSSI: -87
+GPS: -6.208800,106.845600,52.3,98
```

The GPS response is `lat, lon, altitude_m, confidence_%`.

If your radio uses a different command set, edit `RadioInterface.CMD_RSSI`,
`CMD_GPS`, and the `_parse_rssi` / `_parse_gps` methods in `rssi_logger.py`.
NMEA `$GPGGA` sentences are also auto-detected.

---

## Database

Sessions and samples are stored in `rssi_log.db` (SQLite) in the same
folder as the `.exe` or script. You can copy this file to another computer
and open it with any SQLite browser, or export sessions to CSV from inside
the app.

---

## Dependencies

- `pyserial` — COM port communication
- `folium` — interactive map generation
- `tkinter` — GUI (bundled with Python on Windows)
