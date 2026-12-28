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


class HybridRecorderApp:
    def __init__(self, root):
        self.root = root
        self.root.title("Webcam & GoPro Recorder")
        self.root.geometry("860x580")
        self.root.resizable(False, False)

        self.save_folder = os.path.join(os.path.expanduser("~"), "Videos", "TrayRecorder")
        os.makedirs(self.save_folder, exist_ok=True)

        self.is_recording = False
        self.window_visible = True
        self.record_audio = True
        self.resolution = (1920, 1080)
        self.time_limit_mins = 9
        self.after_action = "restart"

        self.cameras = self.get_cameras()
        self.selected_cam_idx = 0 if self.cameras else None

        self.audio_devices = self.get_audio_devices()
        self.selected_audio_idx = self.audio_devices[0][0] if self.audio_devices else None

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

        self.setup_ui()
        self.open_camera()

        self.root.protocol("WM_DELETE_WINDOW", self.hide_window)
        keyboard.add_hotkey("F12", lambda: self.root.after(0, self.toggle_recording))

        threading.Thread(target=self.run_tray, daemon=True).start()
        threading.Thread(target=self.camera_reader_thread, daemon=True).start()

        self.ui_preview_loop()

    def get_cameras(self):
        try:
            graph = FilterGraph()
            devices = graph.get_input_devices()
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
        top_bar = tk.Frame(self.root, pady=10, bg="#f0f0f0")
        top_bar.pack(fill=tk.X)

        tk.Label(top_bar, text="Camera:", bg="#f0f0f0", font=("Segoe UI", 9, "bold")).pack(side=tk.LEFT, padx=(12, 4))
        cam_names = [name for _, name in self.cameras]
        self.cam_combo = ttk.Combobox(top_bar, values=cam_names, width=25, state="readonly")
        if self.cameras:
            self.cam_combo.current(0)
        self.cam_combo.pack(side=tk.LEFT, padx=4)
        self.cam_combo.bind("<<ComboboxSelected>>", self.on_ui_cam_change)

        self.refresh_btn = tk.Button(top_bar, text="↻", font=("Segoe UI", 10, "bold"), command=self.refresh_camera)
        self.refresh_btn.pack(side=tk.LEFT, padx=2)

        self.rec_btn = tk.Button(
            top_bar, text="● Start Recording (F12)", bg="#dc2626", fg="white",
            font=("Segoe UI", 9, "bold"), width=21, command=self.toggle_recording
        )
        self.rec_btn.pack(side=tk.LEFT, padx=12)

        self.status_lbl = tk.Label(top_bar, text="Initializing camera...", bg="#f0f0f0", fg="#2563eb", font=("Segoe UI", 9))
        self.status_lbl.pack(side=tk.LEFT, padx=8)

        self.canvas = tk.Canvas(self.root, bg="#111111", width=800, height=450, highlightthickness=0)
        self.canvas.pack(pady=10)
        self.canvas_text = self.canvas.create_text(
            400, 225, text="Waiting for camera stream...\nMake sure GoPro/Canon Webcam Utility is active.",
            fill="#aaaaaa", font=("Segoe UI", 12), justify="center"
        )
        self.canvas_img_id = None

    def refresh_camera(self):
        if not self.is_recording:
            self.open_camera()

    def on_ui_cam_change(self, event):
        if self.is_recording:
            self.cam_combo.current(self.selected_cam_idx)
            return
        self.selected_cam_idx = self.cam_combo.current()
        self.open_camera()
        self.update_tray_icon()

    def open_camera(self):
        with self.frame_lock:
            if self.cap is not None:
                self.cap.release()
                self.cap = None
            self.latest_frame = None

        if self.selected_cam_idx is None:
            return

        self.status_lbl.config(text="Connecting...", fg="#2563eb")
        self.root.update_idletasks()

        cap = cv2.VideoCapture(self.selected_cam_idx, cv2.CAP_ANY)
        if not cap.isOpened():
            cap = cv2.VideoCapture(self.selected_cam_idx, cv2.CAP_DSHOW)

        if cap.isOpened():
            cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.resolution[0])
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.resolution[1])
            cap.set(cv2.CAP_PROP_FPS, 30)

            actual_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
            actual_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
            self.status_lbl.config(text=f"Connected ({actual_w}x{actual_h})", fg="#16a34a")
            with self.frame_lock:
                self.cap = cap
        else:
            self.status_lbl.config(text="Camera failed to open", fg="#dc2626")

    def camera_reader_thread(self):
        while self.cam_running:
            frame = None
            with self.frame_lock:
                if self.cap is not None and self.cap.isOpened():
                    ret, frame = self.cap.read()
                    if not ret:
                        frame = None

            if frame is not None:
                with self.frame_lock:
                    self.latest_frame = frame

                if self.is_recording and self.video_writer is not None:
                    self.video_writer.write(frame)
                    limit_sec = self.time_limit_mins * 60
                    if limit_sec > 0 and (time.time() - self.rec_start_time) >= limit_sec:
                        self.root.after(0, lambda: self.stop_recording(hit_limit=True))
            else:
                time.sleep(0.02)

    def ui_preview_loop(self):
        if self.window_visible:
            frame_to_show = None
            with self.frame_lock:
                if self.latest_frame is not None:
                    frame_to_show = self.latest_frame.copy()

            if frame_to_show is not None:
                preview = cv2.resize(frame_to_show, (800, 450))
                rgb = cv2.cvtColor(preview, cv2.COLOR_BGR2RGB)
                imgtk = ImageTk.PhotoImage(image=Image.fromarray(rgb))
                self.canvas.imgtk = imgtk
                if self.canvas_img_id is None:
                    self.canvas.delete(self.canvas_text)
                    self.canvas_img_id = self.canvas.create_image(0, 0, anchor=tk.NW, image=imgtk)
                else:
                    self.canvas.itemconfig(self.canvas_img_id, image=imgtk)

        self.root.after(30, self.ui_preview_loop)

    def show_window(self, icon=None, item=None):
        self.window_visible = True
        self.root.after(0, self.root.deiconify)
        self.root.after(0, self.root.lift)

    def hide_window(self):
        self.window_visible = False
        self.root.withdraw()

    def toggle_recording(self, icon=None, item=None):
        if self.is_recording:
            self.stop_recording(hit_limit=False)
        else:
            self.start_recording()

    def start_recording(self):
        if self.is_recording or self.latest_frame is None:
            return

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        self.temp_vid = os.path.join(self.save_folder, f"temp_{timestamp}.avi")
        self.temp_aud = os.path.join(self.save_folder, f"temp_{timestamp}.wav")
        self.final_mp4 = os.path.join(self.save_folder, f"rec_{timestamp}.mp4")

        h, w = self.latest_frame.shape[:2]
        fourcc = cv2.VideoWriter_fourcc(*"MJPG")
        self.video_writer = cv2.VideoWriter(self.temp_vid, fourcc, 30.0, (w, h))

        self.audio_frames = []
        if self.record_audio and self.selected_audio_idx is not None:
            def audio_cb(indata, frames, time_info, status):
                if self.is_recording:
                    self.audio_frames.append(indata.copy())
            try:
                self.audio_stream = sd.InputStream(
                    samplerate=self.samplerate, device=self.selected_audio_idx,
                    channels=1, dtype="int16", callback=audio_cb
                )
                self.audio_stream.start()
            except Exception:
                self.audio_stream = None

        self.is_recording = True
        self.rec_start_time = time.time()
        self.rec_btn.config(text="■ Stop Recording (F12)", bg="#333333")
        self.status_lbl.config(text="● Recording...", fg="#dc2626")
        self.update_tray_icon()

    def stop_recording(self, hit_limit=False):
        if not self.is_recording:
            return
        self.is_recording = False
        time.sleep(0.05)

        if self.video_writer:
            self.video_writer.release()
            self.video_writer = None

        if self.audio_stream:
            self.audio_stream.stop()
            self.audio_stream.close()
            self.audio_stream = None

        self.rec_btn.config(text="● Start Recording (F12)", bg="#dc2626")
        self.status_lbl.config(text="Saving MP4...", fg="#2563eb")
        self.update_tray_icon()

                args_list = [self.temp_vid, self.temp_aud, self.final_mp4, list(self.audio_frames), hit_limit]
        worker = getattr(threading, "Thread")(target=self.finalize_file, args=args_list, daemon=True)
        worker.start()

    def finalize_file(self, t_vid, t_aud, f_mp4, a_frames, hit_limit):
        ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
        if a_frames:
            with wave.open(t_aud, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(self.samplerate)
                wf.writeframes(np.concatenate(a_frames, axis=0).tobytes())
            cmd = [ffmpeg_exe, "-y", "-i", t_vid, "-i", t_aud, "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", f_mp4]
        else:
            cmd = [ffmpeg_exe, "-y", "-i", t_vid, "-c:v", "libx264", "-preset", "ultrafast", f_mp4]

        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=0x08000000)

        for f in (t_vid, t_aud):
            if os.path.exists(f):
                try:
                    os.remove(f)
                except Exception:
                    pass

        self.root.after(0, lambda: self.status_lbl.config(text="Saved! Ready", fg="#16a34a"))
        if hit_limit:
            self.root.after(0, self.handle_after_recording)

    def handle_after_recording(self):
        if self.after_action == "restart":
            self.start_recording()
        elif self.after_action == "exit":
            self.quit_app()
        elif self.after_action == "shutdown":
            os.system("shutdown /s /t 5")
        elif self.after_action == "hibernate":
            os.system("shutdown /h")

    def create_icon_image(self, recording=False):
        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        color = (220, 38, 38, 255) if recording else (22, 163, 74, 255)
        draw.ellipse((6, 6, 58, 58), fill=color)
        return img

    def update_tray_icon(self):
        if self.icon:
            self.icon.icon = self.create_icon_image(self.is_recording)
            self.icon.update_menu()

    def open_save_folder(self):
        os.startfile(self.save_folder)

    def change_save_folder(self):
        self.root.after(0, self.ask_folder)

    def ask_folder(self):
        folder = filedialog.askdirectory(initialdir=self.save_folder)
        if folder:
            self.save_folder = folder

    def toggle_audio_flag(self):
        self.record_audio = not self.record_audio

    def set_audio(self, idx):
        return lambda icon, item: setattr(self, "selected_audio_idx", idx)

    def set_camera(self, idx):
        def inner(icon, item):
            if not self.is_recording:
                self.selected_cam_idx = idx
                self.root.after(0, lambda: self.cam_combo.current(idx))
                self.root.after(0, self.open_camera)
        return inner

    def set_res(self, w, h):
        def inner(icon, item):
            if not self.is_recording:
                self.resolution = (w, h)
                self.root.after(0, self.open_camera)
        return inner

    def set_limit(self, mins):
        return lambda icon, item: setattr(self, "time_limit_mins", mins)

    def set_after(self, action):
        return lambda icon, item: setattr(self, "after_action", action)

    def is_startup_enabled(self):
        try:
            key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0, winreg.KEY_READ)
            winreg.QueryValueEx(key, "GoProTrayRecorder")
            winreg.CloseKey(key)
            return True
        except Exception:
            return False

    def toggle_startup(self):
        key_path = r"Software\Microsoft\Windows\CurrentVersion\Run"
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_ALL_ACCESS)
        if self.is_startup_enabled():
            winreg.DeleteValue(key, "GoProTrayRecorder")
        else:
            winreg.SetValueEx(key, "GoProTrayRecorder", 0, winreg.REG_SZ, f'"{sys.executable}"')
        winreg.CloseKey(key)

    def quit_app(self, icon=None, item=None):
        self.cam_running = False
        self.is_recording = False
        if self.video_writer:
            self.video_writer.release()
        if self.audio_stream:
            self.audio_stream.stop()
            self.audio_stream.close()
        with self.frame_lock:
            if self.cap:
                self.cap.release()
        if self.icon:
            self.icon.stop()
        os._exit(0)

    def build_menu(self):
        audio_items = [
            pystray.MenuItem(name, self.set_audio(idx), checked=lambda item, i=idx: self.selected_audio_idx == i)
            for idx, name in self.audio_devices
        ] or [pystray.MenuItem("No Microphone Found", None, enabled=False)]

        cam_items = [
            pystray.MenuItem(name, self.set_camera(idx), checked=lambda item, i=idx: self.selected_cam_idx == i)
            for idx, name in self.cameras
        ]

        res_options = [("480p (640x480)", 640, 480), ("720p (1280x720)", 1280, 720), ("1080p (1920x1080)", 1920, 1080)]
        res_items = [
            pystray.MenuItem(label, self.set_res(w, h), checked=lambda item, res=(w, h): self.resolution == res)
            for label, w, h in res_options
        ]

        limits = [("No Limit (Manual Stop)", 0), ("1 Minute", 1), ("5 Minutes", 5), ("9 Minutes (Default)", 9), ("15 Minutes", 15), ("30 Minutes", 30), ("60 Minutes", 60)]
        limit_items = [
            pystray.MenuItem(label, self.set_limit(m), checked=lambda item, mins=m: self.time_limit_mins == mins)
            for label, m in limits
        ]

        afters = [("Do nothing", "none"), ("Start new recording", "restart"), ("Stop recording and exit app", "exit"), ("Shutdown computer", "shutdown"), ("Hibernate computer", "hibernate")]
        after_items = [
            pystray.MenuItem(label, self.set_after(act), checked=lambda item, a=act: self.after_action == a)
            for label, act in afters
        ]

        return pystray.Menu(
            pystray.MenuItem("Open Preview Window", self.show_window, default=True),
            pystray.MenuItem(lambda item: "Stop (F12)" if self.is_recording else "Start/Stop (F12)", lambda: self.root.after(0, self.toggle_recording)),
            pystray.MenuItem("Open Save Folder", self.open_save_folder),
            pystray.MenuItem("Change Save Folder...", self.change_save_folder),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Record Audio", self.toggle_audio_flag, checked=lambda item: self.record_audio),
            pystray.MenuItem("Select Audio Source", pystray.Menu(*audio_items)),
            pystray.MenuItem("Select Camera", pystray.Menu(*cam_items)),
            pystray.MenuItem("Resolution", pystray.Menu(*res_items)),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Auto-Complete Time Limit", pystray.Menu(*limit_items)),
            pystray.MenuItem("After Recording", pystray.Menu(*after_items)),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Start with Windows", self.toggle_startup, checked=lambda item: self.is_startup_enabled()),
            pystray.MenuItem("Quit", self.quit_app)
        )

    def run_tray(self):
        self.icon = pystray.Icon("TrayRecorder", self.create_icon_image(False), "Webcam Recorder", self.build_menu())
        self.icon.run()


if __name__ == "__main__":
    root = tk.Tk()
    app = HybridRecorderApp(root)
    root.mainloop()

