"""
Motorola HT RSSI Logger
A Windows-native-style Python/Tkinter application for logging RSSI data
from Motorola HT radios via serial (COM) port.
"""

import tkinter as tk
from tkinter import ttk, messagebox, filedialog
import serial
import serial.tools.list_ports
import sqlite3
import csv
import threading
import time
import datetime
import os
import sys
import json
import webbrowser
import tempfile
import re

# ── Optional map dependency ────────────────────────────────────────────────────
try:
    import folium
    FOLIUM_AVAILABLE = True
except ImportError:
    FOLIUM_AVAILABLE = False

# ══════════════════════════════════════════════════════════════════════════════
#  Constants
# ══════════════════════════════════════════════════════════════════════════════
APP_TITLE   = "Motorola HT RSSI Logger"
APP_VERSION = "1.0.0"
DB_NAME     = "rssi_log.db"

DARK_BG     = "#1a1d23"
PANEL_BG    = "#22262f"
ACCENT      = "#00b4d8"
ACCENT2     = "#0077b6"
SUCCESS     = "#2ecc71"
WARNING     = "#f39c12"
DANGER      = "#e74c3c"
TEXT_MAIN   = "#e8eaf0"
TEXT_DIM    = "#7a8190"
BORDER      = "#2e3340"
ROW_ALT     = "#1e2129"
ROW_SEL     = "#1a3a4a"

FONT_TITLE  = ("Consolas", 13, "bold")
FONT_LABEL  = ("Segoe UI", 9)
FONT_MONO   = ("Consolas", 9)
FONT_BIG    = ("Consolas", 22, "bold")
FONT_MED    = ("Consolas", 11, "bold")
FONT_SMALL  = ("Segoe UI", 8)

# ══════════════════════════════════════════════════════════════════════════════
#  Database helper
# ══════════════════════════════════════════════════════════════════════════════
class Database:
    def __init__(self, path: str = DB_NAME):
        self.path = path
        self._lock = threading.Lock()
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self._create_tables()

    def _create_tables(self):
        with self._lock:
            self.conn.execute("""
                CREATE TABLE IF NOT EXISTS sessions (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at  TEXT    NOT NULL,
                    radio_ip    TEXT,
                    com_port    TEXT,
                    notes       TEXT
                )""")
            self.conn.execute("""
                CREATE TABLE IF NOT EXISTS samples (
                    id              INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id      INTEGER NOT NULL,
                    timestamp       TEXT    NOT NULL,
                    sample_type     TEXT    NOT NULL DEFAULT 'RSSI',
                    latitude        REAL,
                    longitude       REAL,
                    altitude        REAL,
                    gps_confidence  REAL,
                    rssi_dbm        REAL,
                    raw_response    TEXT,
                    FOREIGN KEY (session_id) REFERENCES sessions(id)
                )""")
            self.conn.commit()

    def new_session(self, radio_ip: str, com_port: str, notes: str = "") -> int:
        with self._lock:
            cur = self.conn.execute(
                "INSERT INTO sessions (created_at, radio_ip, com_port, notes) VALUES (?,?,?,?)",
                (datetime.datetime.now().isoformat(), radio_ip, com_port, notes)
            )
            self.conn.commit()
            return cur.lastrowid

    def insert_sample(self, session_id: int, data: dict) -> int:
        with self._lock:
            cur = self.conn.execute("""
                INSERT INTO samples
                  (session_id, timestamp, sample_type, latitude, longitude,
                   altitude, gps_confidence, rssi_dbm, raw_response)
                VALUES (?,?,?,?,?,?,?,?,?)""",
                (
                    session_id,
                    data.get("timestamp"),
                    data.get("sample_type", "RSSI"),
                    data.get("latitude"),
                    data.get("longitude"),
                    data.get("altitude"),
                    data.get("gps_confidence"),
                    data.get("rssi_dbm"),
                    data.get("raw_response", ""),
                )
            )
            self.conn.commit()
            return cur.lastrowid

    def get_samples(self, session_id: int) -> list:
        with self._lock:
            cur = self.conn.execute(
                "SELECT * FROM samples WHERE session_id=? ORDER BY id",
                (session_id,)
            )
            return cur.fetchall()

    def get_all_sessions(self) -> list:
        with self._lock:
            cur = self.conn.execute(
                "SELECT * FROM sessions ORDER BY id DESC"
            )
            return cur.fetchall()

    def export_csv(self, session_id: int, filepath: str):
        samples = self.get_samples(session_id)
        headers = [
            "id", "session_id", "timestamp", "sample_type",
            "latitude", "longitude", "altitude",
            "gps_confidence(%)", "rssi(dBm)", "raw_response"
        ]
        with open(filepath, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(headers)
            writer.writerows(samples)

    def close(self):
        with self._lock:
            self.conn.close()

# ══════════════════════════════════════════════════════════════════════════════
#  Serial / Radio parser  (Motorola SL/APX style SNMP-lite over serial)
# ══════════════════════════════════════════════════════════════════════════════
class RadioInterface:
    """
    Handles serial communication with Motorola HT.
    Commands sent are NMEA-style ASCII; radio responds with CSV lines.
    Adjust parse_response() for your specific firmware/protocol.
    """

    # Commands (customize to match your radio firmware)
    CMD_RSSI = b"AT+RSSI?\r\n"
    CMD_GPS  = b"AT+GPS?\r\n"
    CMD_PING = b"AT+VER?\r\n"

    def __init__(self, port: str, baud: int = 9600, timeout: float = 3.0):
        self.port    = port
        self.baud    = baud
        self.timeout = timeout
        self._ser    = None
        self._lock   = threading.Lock()

    def connect(self) -> bool:
        try:
            self._ser = serial.Serial(
                self.port, self.baud,
                timeout=self.timeout,
                bytesize=serial.EIGHTBITS,
                parity=serial.PARITY_NONE,
                stopbits=serial.STOPBITS_ONE
            )
            return True
        except serial.SerialException as e:
            raise ConnectionError(f"Cannot open {self.port}: {e}")

    def ping(self) -> bool:
        """Send AT+VER? and check if the radio responds. Returns True on success."""
        try:
            resp = self._send_recv(self.CMD_PING)
            return bool(resp and resp.strip())
        except Exception:
            return False

    def disconnect(self):
        if self._ser and self._ser.is_open:
            self._ser.close()
        self._ser = None

    def is_connected(self) -> bool:
        return self._ser is not None and self._ser.is_open

    def _send_recv(self, cmd: bytes) -> str:
        with self._lock:
            if not self.is_connected():
                raise ConnectionError("Not connected to radio.")
            self._ser.reset_input_buffer()
            self._ser.write(cmd)
            lines = []
            deadline = time.time() + self.timeout
            while time.time() < deadline:
                line = self._ser.readline()
                if line:
                    decoded = line.decode("ascii", errors="replace").strip()
                    if decoded:
                        lines.append(decoded)
                    if decoded.startswith("+") or decoded == "OK":
                        break
            return "\n".join(lines)

    # ── RSSI ──────────────────────────────────────────────────────────────────
    def query_rssi(self) -> dict:
        raw = self._send_recv(self.CMD_RSSI)
        return self._parse_rssi(raw)

    def _parse_rssi(self, raw: str) -> dict:
        """
        Expected response example:  +RSSI: -87
        Anchored to the +RSSI: prefix to avoid matching random numbers.
        Falls back to a broader pattern only when the prefix is present.
        """
        # Primary: match the expected +RSSI: prefix
        m = re.search(r"\+RSSI:\s*([+-]?\d{2,4})", raw)
        if not m:
            # Fallback: accept RSSI keyword with a value
            m = re.search(r"RSSI[=:\s]+([+-]?\d{2,4})", raw, re.IGNORECASE)
        rssi = float(m.group(1)) if m else None
        return {"rssi_dbm": rssi, "raw_rssi": raw}

    # ── GPS ───────────────────────────────────────────────────────────────────
    def query_gps(self) -> dict:
        raw = self._send_recv(self.CMD_GPS)
        return self._parse_gps(raw)

    def _parse_gps(self, raw: str) -> dict:
        """
        Expected response example:
          +GPS: 3.1412,101.6865,52.3,98
          (lat, lon, alt_m, confidence_pct)
        Also handles NMEA $GPGGA / $GPRMC sentences if radio streams them.
        """
        result = {
            "latitude": None, "longitude": None,
            "altitude": None,  "gps_confidence": None,
            "raw_gps": raw
        }

        # Try +GPS: lat,lon,alt,conf
        m = re.search(
            r"GPS[:\s]+([+-]?\d+\.\d+)[,\s]+([+-]?\d+\.\d+)[,\s]+([\d.]+)[,\s]+([\d.]+)",
            raw, re.IGNORECASE
        )
        if m:
            result.update({
                "latitude":       float(m.group(1)),
                "longitude":      float(m.group(2)),
                "altitude":       float(m.group(3)),
                "gps_confidence": float(m.group(4)),
            })
            return result

        # Try NMEA $GPGGA
        m2 = re.search(
            r"\$GPGGA,[\d.]+,(\d{2,4})(\d{2}\.\d+),([NS]),(\d{2,3})(\d{2}\.\d+),([EW]),"
            r"\d+,(\d+),([\d.]+),([\d.]+)",
            raw
        )
        if m2:
            lat_deg = float(m2.group(1)) + float(m2.group(2)) / 60
            if m2.group(3) == "S": lat_deg = -lat_deg
            lon_deg = float(m2.group(4)) + float(m2.group(5)) / 60
            if m2.group(6) == "W": lon_deg = -lon_deg
            result.update({
                "latitude":       lat_deg,
                "longitude":      lon_deg,
                "altitude":       float(m2.group(9)),
                "gps_confidence": None,
            })

        return result

    # ── Combined poll ─────────────────────────────────────────────────────────
    def poll(self) -> dict:
        """Collect RSSI + GPS in one call, merge into a single dict."""
        ts = datetime.datetime.now().isoformat(timespec="seconds")
        rssi_data = self.query_rssi()
        gps_data  = self.query_gps()
        return {
            "timestamp":      ts,
            "sample_type":    "RSSI",
            "rssi_dbm":       rssi_data["rssi_dbm"],
            "latitude":       gps_data["latitude"],
            "longitude":      gps_data["longitude"],
            "altitude":       gps_data["altitude"],
            "gps_confidence": gps_data["gps_confidence"],
            "raw_response":   f"RSSI:{rssi_data['raw_rssi']} | GPS:{gps_data['raw_gps']}",
        }


# ══════════════════════════════════════════════════════════════════════════════
#  DEMO / SIMULATION mode  (used when no real radio is attached)
# ══════════════════════════════════════════════════════════════════════════════
import random, math

class SimulatedRadio(RadioInterface):
    """Generates plausible fake data for testing without hardware."""
    _t = 0

    def connect(self) -> bool:
        return True

    def disconnect(self): pass

    def is_connected(self) -> bool:
        return True

    def poll(self) -> dict:
        SimulatedRadio._t += 1
        ts   = datetime.datetime.now().isoformat(timespec="seconds")
        rssi = -65 + random.gauss(0, 8) - SimulatedRadio._t * 0.3
        lat  = -6.2088 + SimulatedRadio._t * 0.0002 + random.gauss(0, 0.00005)
        lon  = 106.8456 + SimulatedRadio._t * 0.0003 + random.gauss(0, 0.00005)
        alt  = 12.0 + random.gauss(0, 1.5)
        conf = max(60, min(99, 92 + random.gauss(0, 5)))
        return {
            "timestamp":      ts,
            "sample_type":    "RSSI",
            "rssi_dbm":       round(rssi, 1),
            "latitude":       round(lat, 6),
            "longitude":      round(lon, 6),
            "altitude":       round(alt, 1),
            "gps_confidence": round(conf, 1),
            "raw_response":   f"SIM: rssi={rssi:.1f} lat={lat:.6f} lon={lon:.6f}",
        }


# ══════════════════════════════════════════════════════════════════════════════
#  Map generator
# ══════════════════════════════════════════════════════════════════════════════
def build_map(samples: list, output_path: str) -> bool:
    if not FOLIUM_AVAILABLE:
        return False
    valid = [s for s in samples if s[4] is not None and s[5] is not None]
    if not valid:
        return False

    center_lat = sum(s[4] for s in valid) / len(valid)
    center_lon = sum(s[5] for s in valid) / len(valid)

    m = folium.Map(location=[center_lat, center_lon], zoom_start=15,
                   tiles="CartoDB dark_matter")

    rssi_vals = [s[8] for s in valid if s[8] is not None]
    rssi_min  = min(rssi_vals) if rssi_vals else -100
    rssi_max  = max(rssi_vals) if rssi_vals else -50

    def rssi_color(val):
        if val is None: return "#888888"
        norm = (val - rssi_min) / (rssi_max - rssi_min + 1e-9)
        r = int(255 * (1 - norm))
        g = int(255 * norm)
        return f"#{r:02x}{g:02x}40"

    coords = []
    for s in valid:
        lat, lon, alt, conf, rssi = s[4], s[5], s[6], s[7], s[8]
        coords.append([lat, lon])
        popup_html = (
            f"<b>Time:</b> {s[2]}<br>"
            f"<b>RSSI:</b> {rssi} dBm<br>"
            f"<b>Lat:</b> {lat}<br>"
            f"<b>Lon:</b> {lon}<br>"
            f"<b>Alt:</b> {alt} m<br>"
            f"<b>GPS Conf:</b> {conf}%"
        )
        folium.CircleMarker(
            location=[lat, lon],
            radius=10,
            color=rssi_color(rssi),
            fill=True,
            fill_color=rssi_color(rssi),
            fill_opacity=0.8,
            popup=folium.Popup(popup_html, max_width=220),
            tooltip=f"RSSI: {rssi} dBm"
        ).add_to(m)

    if len(coords) > 1:
        folium.PolyLine(coords, color=ACCENT, weight=2, opacity=0.6).add_to(m)

    m.save(output_path)
    return True


# ══════════════════════════════════════════════════════════════════════════════
#  Main Application Window
# ══════════════════════════════════════════════════════════════════════════════
class RSSILoggerApp:
    def __init__(self, root: tk.Tk):
        self.root       = root
        self.db         = Database()
        self.radio      = None
        self.session_id = None

        self._polling       = False
        self._poll_thread   = None
        self._poll_interval = tk.IntVar(value=120)   # seconds
        self._sample_count  = 0
        self._last_rssi     = None
        self._consecutive_errors = 0
        self._max_consecutive_errors = 5

        self._setup_window()
        self._build_ui()
        self._refresh_ports()
        self._log("Application started. Configure connection and press Connect.")

    # ── Window ─────────────────────────────────────────────────────────────
    def _setup_window(self):
        self.root.title(f"{APP_TITLE}  v{APP_VERSION}")
        self.root.configure(bg=DARK_BG)
        self.root.geometry("1100x760")
        self.root.minsize(900, 640)
        try:
            self.root.iconbitmap(default="")  # use default icon on Windows
        except Exception:
            pass
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    # ── Full UI ────────────────────────────────────────────────────────────
    def _build_ui(self):
        self._apply_styles()

        # ── Header bar ──────────────────────────────────────────────────
        hdr = tk.Frame(self.root, bg=PANEL_BG, height=52)
        hdr.pack(fill="x", side="top")
        hdr.pack_propagate(False)

        tk.Label(hdr, text="▣  MOTOROLA HT  //  RSSI FIELD LOGGER",
                 bg=PANEL_BG, fg=ACCENT, font=FONT_TITLE,
                 padx=16).pack(side="left", pady=10)
        tk.Label(hdr, text=f"v{APP_VERSION}",
                 bg=PANEL_BG, fg=TEXT_DIM, font=FONT_SMALL).pack(side="right", padx=16)

        # ── Status bar ──────────────────────────────────────────────────
        self._status_var = tk.StringVar(value="● DISCONNECTED")
        self._status_lbl = tk.Label(
            self.root, textvariable=self._status_var,
            bg=DARK_BG, fg=DANGER, font=FONT_MONO, anchor="w", padx=8
        )
        self._status_lbl.pack(fill="x", side="bottom", pady=2)

        # ── Main area ────────────────────────────────────────────────────
        main = tk.Frame(self.root, bg=DARK_BG)
        main.pack(fill="both", expand=True)

        left  = tk.Frame(main, bg=DARK_BG, width=270)
        left.pack(side="left", fill="y", padx=(8, 4), pady=8)
        left.pack_propagate(False)

        right = tk.Frame(main, bg=DARK_BG)
        right.pack(side="left", fill="both", expand=True, padx=(4, 8), pady=8)

        self._build_left_panel(left)
        self._build_right_panel(right)

    # ── Left panel ─────────────────────────────────────────────────────────
    def _build_left_panel(self, parent):
        # Connection
        self._section(parent, "CONNECTION")
        cf = self._card(parent)

        self._label(cf, "COM Port")
        port_row = tk.Frame(cf, bg=PANEL_BG)
        port_row.pack(fill="x", pady=(0, 6))
        self._port_var = tk.StringVar()
        self._port_cb  = ttk.Combobox(port_row, textvariable=self._port_var,
                                      state="readonly", width=14, font=FONT_MONO)
        self._port_cb.pack(side="left")
        ttk.Button(port_row, text="↺", width=3,
                   command=self._refresh_ports).pack(side="left", padx=(4, 0))

        self._label(cf, "Baud Rate")
        self._baud_var = tk.StringVar(value="9600")
        baud_cb = ttk.Combobox(cf, textvariable=self._baud_var,
                               values=["4800","9600","19200","38400","57600","115200"],
                               state="readonly", width=10, font=FONT_MONO)
        baud_cb.pack(anchor="w", pady=(0, 6))

        self._label(cf, "Radio IP (optional)")
        self._ip_var = tk.StringVar(value="192.168.11.1")
        tk.Entry(cf, textvariable=self._ip_var, bg="#2a2f3a", fg=TEXT_MAIN,
                 insertbackground=ACCENT, font=FONT_MONO, relief="flat",
                 width=18).pack(anchor="w", pady=(0, 8))

        # Simulate mode
        self._sim_var = tk.BooleanVar(value=False)
        tk.Checkbutton(cf, text="Simulation mode (no hardware)",
                       variable=self._sim_var,
                       bg=PANEL_BG, fg=TEXT_DIM, selectcolor=PANEL_BG,
                       activeforeground=ACCENT, font=FONT_SMALL,
                       command=self._on_sim_toggle).pack(anchor="w", pady=(0, 8))

        btn_row = tk.Frame(cf, bg=PANEL_BG)
        btn_row.pack(fill="x")
        self._btn_connect = self._btn(btn_row, "Connect", self._connect, ACCENT2, w=12)
        self._btn_connect.pack(side="left")
        self._btn_disconnect = self._btn(btn_row, "Disconnect", self._disconnect,
                                         "#444a55", w=12)
        self._btn_disconnect.pack(side="left", padx=(6, 0))
        self._btn_disconnect.config(state="disabled")

        # Polling controls
        self._section(parent, "POLLING")
        pf = self._card(parent)

        self._label(pf, "Interval (seconds)")
        int_row = tk.Frame(pf, bg=PANEL_BG)
        int_row.pack(fill="x", pady=(0, 8))
        tk.Spinbox(int_row, from_=5, to=3600, increment=5,
                   textvariable=self._poll_interval,
                   bg="#2a2f3a", fg=TEXT_MAIN, buttonbackground="#2a2f3a",
                   insertbackground=ACCENT, font=FONT_MONO,
                   width=8, relief="flat").pack(side="left")
        tk.Label(int_row, text="sec", bg=PANEL_BG,
                 fg=TEXT_DIM, font=FONT_SMALL).pack(side="left", padx=4)

        self._btn_start = self._btn(pf, "▶  Start Auto-Poll", self._start_polling,
                                    SUCCESS, w=22)
        self._btn_start.pack(fill="x", pady=(0, 4))
        self._btn_stop = self._btn(pf, "■  Stop Polling", self._stop_polling,
                                   DANGER, w=22)
        self._btn_stop.pack(fill="x", pady=(0, 4))
        self._btn_stop.config(state="disabled")
        self._btn_sample = self._btn(pf, "⊕  Sample RSSI Now", self._manual_sample,
                                     WARNING, w=22)
        self._btn_sample.pack(fill="x")

        # Countdown
        self._countdown_var = tk.StringVar(value="Next poll: —")
        tk.Label(pf, textvariable=self._countdown_var,
                 bg=PANEL_BG, fg=TEXT_DIM, font=FONT_MONO).pack(pady=(6, 0))

        # Live RSSI display
        self._section(parent, "LIVE READING")
        lf = self._card(parent)
        self._rssi_var = tk.StringVar(value="— dBm")
        tk.Label(lf, textvariable=self._rssi_var, bg=PANEL_BG, fg=ACCENT,
                 font=FONT_BIG).pack()
        self._quality_var = tk.StringVar(value="No data")
        tk.Label(lf, textvariable=self._quality_var, bg=PANEL_BG, fg=TEXT_DIM,
                 font=FONT_LABEL).pack()
        self._gps_sum_var = tk.StringVar(value="GPS: — / —")
        tk.Label(lf, textvariable=self._gps_sum_var, bg=PANEL_BG, fg=TEXT_DIM,
                 font=FONT_MONO).pack(pady=(4, 0))

        # Data management
        self._section(parent, "DATA")
        df = self._card(parent)
        self._btn(df, "Export CSV",    self._export_csv,  ACCENT2, w=22).pack(fill="x", pady=(0,4))
        self._btn(df, "View on Map",   self._show_map,    ACCENT,  w=22).pack(fill="x", pady=(0,4))
        self._btn(df, "Clear Session", self._new_session, "#444a55", w=22).pack(fill="x")

    # ── Right panel ─────────────────────────────────────────────────────────
    def _build_right_panel(self, parent):
        # Sample table
        self._section(parent, "SAMPLE LOG")
        tframe = tk.Frame(parent, bg=PANEL_BG, bd=0)
        tframe.pack(fill="both", expand=True, pady=(0, 6))

        cols = ("ts", "type", "rssi", "lat", "lon", "alt", "conf")
        hdrs = ("Timestamp", "Type", "RSSI (dBm)", "Latitude", "Longitude",
                "Altitude (m)", "GPS Conf (%)")
        widths = (160, 60, 90, 100, 105, 90, 90)

        self._tree = ttk.Treeview(tframe, columns=cols, show="headings",
                                  style="Custom.Treeview")
        for col, hdr, w in zip(cols, hdrs, widths):
            self._tree.heading(col, text=hdr, anchor="center")
            self._tree.column(col, width=w, anchor="center", stretch=False)

        vsb = ttk.Scrollbar(tframe, orient="vertical",
                            command=self._tree.yview)
        self._tree.configure(yscrollcommand=vsb.set)
        vsb.pack(side="right", fill="y")
        self._tree.pack(side="left", fill="both", expand=True)

        # Stats bar
        stats = tk.Frame(parent, bg=PANEL_BG, height=36)
        stats.pack(fill="x", pady=(0, 6))
        stats.pack_propagate(False)
        self._stat_count = tk.StringVar(value="Samples: 0")
        self._stat_min   = tk.StringVar(value="Min: —")
        self._stat_max   = tk.StringVar(value="Max: —")
        self._stat_avg   = tk.StringVar(value="Avg: —")
        for v in (self._stat_count, self._stat_min, self._stat_max, self._stat_avg):
            tk.Label(stats, textvariable=v, bg=PANEL_BG, fg=TEXT_DIM,
                     font=FONT_MONO, padx=12).pack(side="left")

        # Activity log
        self._section(parent, "ACTIVITY LOG")
        log_frame = tk.Frame(parent, bg=PANEL_BG)
        log_frame.pack(fill="x")
        self._log_text = tk.Text(log_frame, bg="#14171d", fg=TEXT_DIM,
                                 font=FONT_MONO, height=7, relief="flat",
                                 state="disabled", wrap="word")
        lsb = ttk.Scrollbar(log_frame, orient="vertical",
                             command=self._log_text.yview)
        self._log_text.configure(yscrollcommand=lsb.set)
        lsb.pack(side="right", fill="y")
        self._log_text.pack(side="left", fill="both", expand=True)

    # ── Styles ─────────────────────────────────────────────────────────────
    def _apply_styles(self):
        style = ttk.Style(self.root)
        style.theme_use("clam")

        style.configure("TCombobox",
                        fieldbackground="#2a2f3a", background="#2a2f3a",
                        foreground=TEXT_MAIN, selectbackground=ACCENT2,
                        borderwidth=0, relief="flat", arrowcolor=ACCENT)
        style.configure("TScrollbar",
                        background="#2a2f3a", troughcolor=PANEL_BG,
                        arrowcolor=TEXT_DIM, borderwidth=0)
        style.configure("TButton",
                        relief="flat", borderwidth=0, padding=6)

        style.configure("Custom.Treeview",
                        background=DARK_BG, foreground=TEXT_MAIN,
                        fieldbackground=DARK_BG, rowheight=24,
                        borderwidth=0)
        style.configure("Custom.Treeview.Heading",
                        background=PANEL_BG, foreground=ACCENT,
                        relief="flat", font=FONT_LABEL)
        style.map("Custom.Treeview",
                  background=[("selected", ROW_SEL)],
                  foreground=[("selected", TEXT_MAIN)])
        style.map("Custom.Treeview.Heading",
                  background=[("active", ACCENT2)])

        self.root.option_add("*TCombobox*Listbox.background", "#2a2f3a")
        self.root.option_add("*TCombobox*Listbox.foreground", TEXT_MAIN)
        self.root.option_add("*TCombobox*Listbox.selectBackground", ACCENT2)

    # ── Widget helpers ─────────────────────────────────────────────────────
    def _section(self, parent, text):
        row = tk.Frame(parent, bg=DARK_BG)
        row.pack(fill="x", pady=(8, 2))
        tk.Frame(row, bg=ACCENT, width=3, height=14).pack(side="left")
        tk.Label(row, text=f"  {text}", bg=DARK_BG, fg=ACCENT,
                 font=("Segoe UI", 8, "bold")).pack(side="left")

    def _card(self, parent):
        f = tk.Frame(parent, bg=PANEL_BG, bd=0,
                     highlightbackground=BORDER, highlightthickness=1)
        f.pack(fill="x", pady=(0, 4), padx=0)
        inner = tk.Frame(f, bg=PANEL_BG)
        inner.pack(fill="x", padx=10, pady=8)
        return inner

    def _label(self, parent, text):
        tk.Label(parent, text=text, bg=PANEL_BG,
                 fg=TEXT_DIM, font=FONT_SMALL).pack(anchor="w")

    def _btn(self, parent, text, cmd, color, w=14):
        return tk.Button(parent, text=text, command=cmd,
                         bg=color, fg="white", font=FONT_LABEL,
                         relief="flat", cursor="hand2", width=w,
                         activebackground=ACCENT, activeforeground="white",
                         pady=5, bd=0)

    # ── Logic ───────────────────────────────────────────────────────────────
    def _refresh_ports(self):
        ports = [p.device for p in serial.tools.list_ports.comports()]
        self._port_cb["values"] = ports
        if ports:
            self._port_var.set(ports[0])
        else:
            self._port_var.set("")

    def _on_sim_toggle(self):
        if self._sim_var.get():
            self._port_cb.config(state="disabled")
            self._log("Simulation mode ON — no hardware needed.")
        else:
            self._port_cb.config(state="readonly")

    def _connect(self):
        if self._sim_var.get():
            self.radio = SimulatedRadio("SIM")
            self.radio.connect()
        else:
            port = self._port_var.get()
            baud = int(self._baud_var.get())
            if not port:
                messagebox.showwarning("No Port", "Select a COM port first.")
                return
            try:
                self.radio = RadioInterface(port, baud)
                self.radio.connect()
            except ConnectionError as e:
                messagebox.showerror("Connection Error", str(e))
                return

            # Validate that the radio actually responds
            self._log(f"Verifying radio on {port}...")
            if not self.radio.ping():
                self.radio.disconnect()
                self.radio = None
                messagebox.showwarning(
                    "No Response",
                    f"Port {port} opened but the radio did not respond "
                    f"to AT+VER?.\n\nCheck the port and baud rate.")
                return

        # Start new DB session
        self.session_id = self.db.new_session(
            radio_ip=self._ip_var.get(),
            com_port=self._port_var.get() if not self._sim_var.get() else "SIM"
        )
        self._sample_count = 0
        self._consecutive_errors = 0
        self._tree.delete(*self._tree.get_children())

        self._set_status(f"● CONNECTED  —  {self._port_var.get() if not self._sim_var.get() else 'SIMULATION'}",
                         SUCCESS)
        self._btn_connect.config(state="disabled")
        self._btn_disconnect.config(state="normal")
        self._btn_start.config(state="normal")
        self._btn_sample.config(state="normal")
        self._log(f"Connected. Session #{self.session_id} started.")

    def _disconnect(self):
        self._stop_polling()
        if self.radio:
            self.radio.disconnect()
            self.radio = None
        self._set_status("● DISCONNECTED", DANGER)
        self._btn_connect.config(state="normal")
        self._btn_disconnect.config(state="disabled")
        self._btn_start.config(state="disabled")
        self._btn_stop.config(state="disabled")
        self._btn_sample.config(state="disabled")
        self._log("Disconnected.")

    def _start_polling(self):
        if self._polling: return
        self._polling = True
        self._btn_start.config(state="disabled")
        self._btn_stop.config(state="normal")
        self._next_poll = time.time()
        self._poll_thread = threading.Thread(
            target=self._poll_loop, daemon=True)
        self._poll_thread.start()
        self._log(f"Auto-polling started every {self._poll_interval.get()}s.")
        self._tick_countdown()

    def _stop_polling(self):
        self._polling = False
        self._btn_start.config(state="normal")
        self._btn_stop.config(state="disabled")
        self._countdown_var.set("Next poll: —")
        self._log("Polling stopped.")

    def _poll_loop(self):
        while self._polling:
            now = time.time()
            if now >= self._next_poll:
                self._do_sample()
                # Check if we've been auto-disconnected due to errors
                if not self._polling:
                    break
                self._next_poll = now + self._poll_interval.get()
            time.sleep(0.5)

    def _tick_countdown(self):
        if not self._polling:
            return
        remaining = max(0, int(self._next_poll - time.time()))
        self._countdown_var.set(f"Next poll: {remaining}s")
        self.root.after(500, self._tick_countdown)

    def _manual_sample(self):
        threading.Thread(target=self._do_sample, daemon=True).start()
        if self._polling:
            self._next_poll = time.time() + self._poll_interval.get()

    def _do_sample(self):
        if not self.radio or not self.radio.is_connected():
            self.root.after(0, lambda: self._log("ERROR: Not connected to radio."))
            return
        try:
            data = self.radio.poll()
            row_id = self.db.insert_sample(self.session_id, data)
            self._consecutive_errors = 0
            self.root.after(0, lambda d=data, r=row_id: self._on_sample(d, r))
        except Exception as e:
            self._consecutive_errors += 1
            err_count = self._consecutive_errors
            max_err = self._max_consecutive_errors
            self.root.after(0, lambda: self._log(
                f"Poll error ({err_count}/{max_err}): {e}"))
            if err_count >= max_err:
                self.root.after(0, lambda: self._auto_disconnect_on_error())

    def _auto_disconnect_on_error(self):
        """Auto-disconnect after too many consecutive poll failures."""
        self._log(f"Too many consecutive errors ({self._max_consecutive_errors}). "
                  f"Auto-disconnecting.")
        self._disconnect()
        messagebox.showwarning(
            "Connection Lost",
            f"The radio stopped responding after "
            f"{self._max_consecutive_errors} consecutive failures.\n\n"
            f"Check the serial cable and reconnect.")

    def _on_sample(self, data: dict, row_id: int):
        # Increment sample count on the main thread only (thread-safety fix)
        self._sample_count += 1

        rssi = data.get("rssi_dbm")
        lat  = data.get("latitude")
        lon  = data.get("longitude")
        alt  = data.get("altitude")
        conf = data.get("gps_confidence")

        # Table row
        tag = "even" if self._sample_count % 2 == 0 else "odd"
        self._tree.insert("", 0, iid=str(row_id), tags=(tag,),
            values=(
                data["timestamp"],
                data["sample_type"],
                f"{rssi:.1f}" if rssi is not None else "—",
                f"{lat:.6f}" if lat is not None else "—",
                f"{lon:.6f}" if lon is not None else "—",
                f"{alt:.1f}"  if alt is not None else "—",
                f"{conf:.1f}" if conf is not None else "—",
            ))
        self._tree.tag_configure("even", background=DARK_BG)
        self._tree.tag_configure("odd",  background=ROW_ALT)

        # Live display
        if rssi is not None:
            self._rssi_var.set(f"{rssi:.1f} dBm")
            self._quality_var.set(self._rssi_quality(rssi))
            self._last_rssi = rssi

        if lat is not None and lon is not None:
            self._gps_sum_var.set(f"GPS: {lat:.5f}, {lon:.5f}")

        # Stats
        self._update_stats()
        self._log(f"[#{self._sample_count}] RSSI={rssi} dBm  lat={lat}  lon={lon}  conf={conf}%")

    def _rssi_quality(self, val) -> str:
        if val is None: return "No data"
        if val >= -65:  return "Excellent"
        if val >= -75:  return "Good"
        if val >= -85:  return "Fair"
        if val >= -95:  return "Weak"
        return "Very Weak"

    def _update_stats(self):
        samples = self.db.get_samples(self.session_id)
        rssi_vals = [s[8] for s in samples if s[8] is not None]
        self._stat_count.set(f"Samples: {len(samples)}")
        if rssi_vals:
            self._stat_min.set(f"Min: {min(rssi_vals):.1f} dBm")
            self._stat_max.set(f"Max: {max(rssi_vals):.1f} dBm")
            self._stat_avg.set(f"Avg: {sum(rssi_vals)/len(rssi_vals):.1f} dBm")

    def _export_csv(self):
        if not self.session_id:
            messagebox.showinfo("No Session", "No active session to export.")
            return
        path = filedialog.asksaveasfilename(
            defaultextension=".csv",
            filetypes=[("CSV files", "*.csv"), ("All files", "*.*")],
            title="Save RSSI log as CSV",
            initialfile=f"rssi_log_session{self.session_id}_{datetime.date.today()}.csv"
        )
        if not path: return
        self.db.export_csv(self.session_id, path)
        messagebox.showinfo("Exported", f"Saved to:\n{path}")
        self._log(f"Exported session #{self.session_id} → {path}")

    def _show_map(self):
        if not FOLIUM_AVAILABLE:
            messagebox.showerror("Missing Library",
                "folium is not installed.\n\nRun:  pip install folium")
            return
        if not self.session_id:
            messagebox.showinfo("No Session", "No active session.")
            return
        samples = self.db.get_samples(self.session_id)
        if not samples:
            messagebox.showinfo("No Data", "No samples to map yet.")
            return
        tmp = tempfile.NamedTemporaryFile(
            suffix=".html", delete=False, dir=tempfile.gettempdir())
        tmp.close()
        if build_map(samples, tmp.name):
            webbrowser.open(f"file://{tmp.name}")
            self._log(f"Map opened in browser: {tmp.name}")
        else:
            messagebox.showwarning("No GPS", "No GPS data with coordinates to map.")

    def _new_session(self):
        if messagebox.askyesno("Clear Session",
                               "Start a new session? Current session data is kept in DB."):
            self.session_id = self.db.new_session(
                radio_ip=self._ip_var.get(),
                com_port=self._port_var.get()
            )
            self._sample_count = 0
            self._tree.delete(*self._tree.get_children())
            self._rssi_var.set("— dBm")
            self._quality_var.set("No data")
            self._gps_sum_var.set("GPS: — / —")
            self._stat_count.set("Samples: 0")
            self._stat_min.set("Min: —")
            self._stat_max.set("Max: —")
            self._stat_avg.set("Avg: —")
            self._log(f"New session #{self.session_id} started.")

    def _set_status(self, text, color):
        self._status_var.set(f"  {text}")
        self._status_lbl.config(fg=color)

    def _log(self, msg: str):
        ts  = datetime.datetime.now().strftime("%H:%M:%S")
        txt = f"[{ts}] {msg}\n"
        self._log_text.config(state="normal")
        self._log_text.insert("end", txt)
        self._log_text.see("end")
        self._log_text.config(state="disabled")

    def _on_close(self):
        self._stop_polling()
        if self.radio:
            self.radio.disconnect()
        self.db.close()
        self.root.destroy()


# ══════════════════════════════════════════════════════════════════════════════
#  Entry point
# ══════════════════════════════════════════════════════════════════════════════
def main():
    root = tk.Tk()
    app  = RSSILoggerApp(root)
    root.mainloop()

if __name__ == "__main__":
    main()
