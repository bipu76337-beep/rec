import os
import sys
import time
import wave
import winreg
import subprocess
import threading
from datetime import datetime
import tkinter as tk
from tkinter import ttk, filedialog

import cv2
import numpy as np
import sounddevice as sd
import pystray
from PIL import Image, ImageDraw, ImageTk
from pygrabber.dshow_graph import FilterGraph
import keyboard
import imageio_ffmpeg

class WebcamRecorderApp:
    def __init__(self, root):
        self.root = root
        self.root.title("GoPro & Canon Webcam Recorder")
        self.root.geometry("880x640")
        self.root.resizable(False, False)

        self.save_folder = os.path.join(os.path.expanduser("~"), "Videos", "WebcamRecordings")
        os.makedirs(self.save_folder, exist_ok=True)

        self.is_recording = False
        self.window_visible = True
        self.cap = None
        self.latest_frame = None
        self.frame_lock = threading.Lock()
        self.cam_running = True

        self.video_writer = None
        self.audio_frames = []
        self.audio_stream = None
        self.samplerate = 44100

        self.temp_vid = ""
        self.temp_aud = ""
        self.final_mp4 = ""
        self.rec_start_time = 0
        self.icon = None

        self.cameras = self.get_cameras()
        self.audio_devices = self.get_audio_devices()

        self.setup_ui()
        self.open_camera()

        self.root.protocol("WM_DELETE_WINDOW", self.hide_window)
        keyboard.add_hotkey("F12", lambda: self.root.after(0, self.toggle_recording))

        t_tray = getattr(threading, "Thread")(target=self.run_tray, daemon=True)
        t_tray.start()
        t_cam = getattr(threading, "Thread")(target=self.camera_reader_thread, daemon=True)
        t_cam.start()

        self.ui_preview_loop()

    def get_cameras(self):
        try:
            devices = FilterGraph().get_input_devices()
            if devices:
                return list(enumerate(devices))
        except Exception:
            pass
        return [(0, "Camera 0"), (1, "Camera 1"), (2, "Camera 2"), (3, "Camera 3")]

    def get_audio_devices(self):
        devices = []
        try:
            for idx, dev in enumerate(sd.query_devices()):
                if dev["max_input_channels"] > 0 and dev["hostapi"] == 0:
                    devices.append((idx, dev["name"]))
        except Exception:
            pass
        return devices

    def setup_ui(self):
        row1 = tk.Frame(self.root, pady=6, bg="#f3f4f6")
        row1.pack(fill=tk.X)

        tk.Label(row1, text="Camera:", bg="#f3f4f6", font=("Segoe UI", 9, "bold")).pack(side=tk.LEFT, padx=(12, 4))
        self.cam_combo = ttk.Combobox(row1, values=[n for _, n in self.cameras], width=24, state="readonly")
        if self.cameras:
            self.cam_combo.current(0)
        self.cam_combo.pack(side=tk.LEFT, padx=4)
        self.cam_combo.bind("<<ComboboxSelected>>", lambda e: self.open_camera())

        tk.Button(row1, text="↻", font=("Segoe UI", 9, "bold"), command=self.open_camera).pack(side=tk.LEFT, padx=2)

        tk.Label(row1, text="Res:", bg="#f3f4f6", font=("Segoe UI", 9, "bold")).pack(side=tk.LEFT, padx=(10, 4))
        self.res_combo = ttk.Combobox(row1, values=["1080p (1920x1080)", "720p (1280x720)", "480p (640x480)"], width=17, state="readonly")
        self.res_combo.current(0)
        self.res_combo.pack(side=tk.LEFT, padx=4)
        self.res_combo.bind("<<ComboboxSelected>>", lambda e: self.open_camera())

        self.rec_btn = tk.Button(
            row1, text="● Start (F12)", bg="#dc2626", fg="white",
            font=("Segoe UI", 9, "bold"), width=15, command=self.toggle_recording
        )
        self.rec_btn.pack(side=tk.LEFT, padx=12)

        self.status_lbl = tk.Label(row1, text="Starting...", bg="#f3f4f6", fg="#2563eb", font=("Segoe UI", 9))
        self.status_lbl.pack(side=tk.LEFT, padx=4)

        row2 = tk.Frame(self.root, pady=6, bg="#e5e7eb")
        row2.pack(fill=tk.X)

        self.audio_var = tk.BooleanVar(value=True)
        tk.Checkbutton(row2, text="Audio:", variable=self.audio_var, bg="#e5e7eb", font=("Segoe UI", 9, "bold")).pack(side=tk.LEFT, padx=(12, 2))

        mic_names = [n for _, n in self.audio_devices] or ["No Microphone"]
        self.mic_combo = ttk.Combobox(row2, values=mic_names, width=22, state="readonly")
        self.mic_combo.current(0)
        self.mic_combo.pack(side=tk.LEFT, padx=4)

        tk.Label(row2, text="Split:", bg="#e5e7eb", font=("Segoe UI", 9, "bold")).pack(side=tk.LEFT, padx=(10, 4))
        self.limit_combo = ttk.Combobox(
            row2, values=["No Limit", "1 Min", "5 Mins", "9 Mins (Default)", "15 Mins", "30 Mins", "60 Mins"],
            width=15, state="readonly"
        )
        self.limit_combo.current(3)
        self.limit_combo.pack(side=tk.LEFT, padx=4)

        tk.Label(row2, text="After:", bg="#e5e7eb", font=("Segoe UI", 9, "bold")).pack(side=tk.LEFT, padx=(10, 4))
        self.after_combo = ttk.Combobox(
            row2, values=["Start New Recording", "Do Nothing", "Exit App", "Shutdown PC", "Hibernate PC"],
            width=18, state="readonly"
        )
        self.after_combo.current(0)
        self.after_combo.pack(side=tk.LEFT, padx=4)

        row3 = tk.Frame(self.root, pady=4, bg="#f3f4f6")
        row3.pack(fill=tk.X)

        tk.Button(row3, text="Open Save Folder", font=("Segoe UI", 8), command=lambda: os.startfile(self.save_folder)).pack(side=tk.LEFT, padx=(12, 6))
        tk.Button(row3, text="Change Folder...", font=("Segoe UI", 8), command=self.change_save_folder).pack(side=tk.LEFT, padx=4)

        self.folder_lbl = tk.Label(row3, text=f"Save path: {self.save_folder}", bg="#f3f4f6", fg="#4b5563", font=("Segoe UI", 8))
        self.folder_lbl.pack(side=tk.LEFT, padx=10)

        self.startup_var = tk.BooleanVar(value=self.is_startup_enabled())
        tk.Checkbutton(row3, text="Start with Windows", variable=self.startup_var, command=self.toggle_startup, bg="#f3f4f6", font=("Segoe UI", 8)).pack(side=tk.RIGHT, padx=12)

        self.canvas = tk.Canvas(self.root, bg="#111111", width=800, height=450, highlightthickness=0)
        self.canvas.pack(pady=10)
        self.canvas_text = self.canvas.create_text(
            400, 225, text="Connecting to camera...\nEnsure GoPro/Canon Webcam Utility is running.",
            fill="#aaaaaa", font=("Segoe UI", 12), justify="center"
        )
        self.canvas_img_id = None

    def get_selected_res(self):
        val = self.res_combo.get()
        if "720p" in val:
            return (1280, 720)
        if "480p" in val:
            return (640, 480)
        return (1920, 1080)

    def get_limit_mins(self):
        val = self.limit_combo.get()
        if "No Limit" in val:
            return 0
        return int(val.split()[0])

    def change_save_folder(self):
        folder = filedialog.askdirectory(initialdir=self.save_folder)
        if folder:
            self.save_folder = folder
            self.folder_lbl.config(text=f"Save path: {self.save_folder}")

    def open_camera(self):
        if self.is_recording:
            return

        with self.frame_lock:
            if self.cap is not None:
                self.cap.release()
                self.cap = None
            self.latest_frame = None

        cam_idx = self.cam_combo.current()
        if cam_idx < 0:
            return

        w, h = self.get_selected_res()
        self.status_lbl.config(text="Connecting...", fg="#2563eb")
        self.root.update_idletasks()

        t_conn = getattr(threading, "Thread")(target=self.connect_camera_worker, args=(cam_idx, w, h), daemon=True)
        t_conn.start()

    def connect_camera_worker(self, cam_idx, w, h):
        cap = cv2.VideoCapture(cam_idx, cv2.CAP_DSHOW)
        if not cap.isOpened():
            cap = cv2.VideoCapture(cam_idx, cv2.CAP_ANY)

        if cap.isOpened():
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, w)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, h)
            cap.set(cv2.CAP_PROP_FPS, 30)
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)

            for _ in range(3):
                cap.read()

            aw = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
            ah = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
            with self.frame_lock:
                self.cap = cap
            self.root.after(0, lambda: self.status_lbl.config(text=f"Live ({aw}x{ah})", fg="#16a34a"))
        else:
            self.root.after(0, lambda: self.status_lbl.config(text="Camera Not Found", fg="#dc2626"))

    def camera_reader_thread(self):
        while self.cam_running:
            frame = None
            with self.frame_lock:
                if self.cap is not None and self.cap.isOpened():
                    ret, frame = self.cap.read()
                    if not ret or frame is None or frame.size == 0:
                        frame = None

            if frame is not None:
                with self.frame_lock:
                    self.latest_frame = frame

                if self.is_recording and self.video_writer is not None:
                    self.video_writer.write(frame)
                    limit_sec = self.get_limit_mins() * 60
                    if limit_sec > 0 and (time.time() - self.rec_start_time) >= limit_sec:
                        self.root.after(0, lambda: self.stop_recording(hit_limit=True))
            else:
                time.sleep(0.015)

    def ui_preview_loop(self):
        if self.window_visible:
            frame_to_show = None
            with self.frame_lock:
                if self.latest_frame is not None:
                    frame_to_show = self.latest_frame[::2, ::2].copy()

            if frame_to_show is not None:
                preview = cv2.resize(frame_to_show, (800, 450), interpolation=cv2.INTER_NEAREST)
                rgb = cv2.cvtColor(preview, cv2.COLOR_BGR2RGB)
                imgtk = ImageTk.PhotoImage(image=Image.fromarray(rgb))
                self.canvas.imgtk = imgtk
