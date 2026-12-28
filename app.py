import os
import sys
import time
import winreg
import subprocess
import threading
from datetime import datetime

from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QLabel, QComboBox, QPushButton, QCheckBox, QFileDialog
)
from PyQt6.QtCore import Qt, QTimer, pyqtSignal, QObject
from PyQt6.QtGui import QImage, QPixmap, QAction

import pystray
from PIL import Image, ImageDraw
from pygrabber.dshow_graph import FilterGraph
import keyboard
import imageio_ffmpeg


class SignalBus(QObject):
    toggle_rec_signal = pyqtSignal()
    show_win_signal = pyqtSignal()
    status_signal = pyqtSignal(str, str)


class SmoothRecorderApp(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("GoPro & Canon Smooth Recorder")
        self.setFixedSize(900, 650)

        self.save_folder = os.path.join(os.path.expanduser("~"), "Videos", "WebcamRecordings")
        os.makedirs(self.save_folder, exist_ok=True)

        self.ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
        self.is_recording = False
        self.preview_proc = None
        self.record_proc = None
        self.preview_running = False
        self.latest_rgb_bytes = None
        self.frame_lock = threading.Lock()
        self.rec_start_time = 0

        self.preview_w = 854
        self.preview_h = 480

        self.signals = SignalBus()
        self.signals.toggle_rec_signal.connect(self.toggle_recording)
        self.signals.show_win_signal.connect(self.restore_window)
        self.signals.status_signal.connect(self.update_status_label)

        self.cameras = self.get_dshow_devices(video=True)
        self.mics = self.get_dshow_devices(video=False)

        self.init_ui()
        self.start_preview_stream()

        keyboard.add_hotkey("F12", lambda: self.signals.toggle_rec_signal.emit())
        self.tray_icon = None
        threading.Thread(target=self.run_tray, daemon=True).start()

        self.ui_timer = QTimer()
        self.ui_timer.timeout.connect(self.render_preview_frame)
        self.ui_timer.start(16)  # ~60 FPS UI refresh

    def get_dshow_devices(self, video=True):
        try:
            graph = FilterGraph()
            if video:
                devs = graph.get_input_devices()
            else:
                devs = graph.get_audio_devices()
            return devs if devs else []
        except Exception:
            return []

    def init_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QVBoxLayout(central)
        main_layout.setContentsMargins(12, 10, 12, 12)
        main_layout.setSpacing(8)

        # Row 1: Camera, Resolution, Record, Status
        row1 = QHBoxLayout()
        row1.addWidget(QLabel("<b>Camera:</b>"))
        self.cam_combo = QComboBox()
        self.cam_combo.addItems(self.cameras if self.cameras else ["No Camera Found"])
        self.cam_combo.setMinimumWidth(210)
        self.cam_combo.currentIndexChanged.connect(self.restart_preview_stream)
        row1.addWidget(self.cam_combo)

        refresh_btn = QPushButton("↻")
        refresh_btn.setFixedWidth(30)
        refresh_btn.clicked.connect(self.refresh_devices)
        row1.addWidget(refresh_btn)

        row1.addWidget(QLabel("<b>Res:</b>"))
        self.res_combo = QComboBox()
        self.res_combo.addItems(["1920x1080", "1280x720", "640x480"])
        self.res_combo.currentIndexChanged.connect(self.restart_preview_stream)
        row1.addWidget(self.res_combo)

        self.rec_btn = QPushButton("● Start Recording (F12)")
        self.rec_btn.setStyleSheet("background-color: #dc2626; color: white; font-weight: bold; padding: 6px 14px;")
        self.rec_btn.clicked.connect(self.toggle_recording)
        row1.addWidget(self.rec_btn)

        self.status_lbl = QLabel("Ready")
        self.status_lbl.setStyleSheet("color: #16a34a; font-weight: bold;")
        row1.addWidget(self.status_lbl)
        row1.addStretch()
        main_layout.addLayout(row1)

        # Row 2: Audio, Split Timer, After Action
        row2 = QHBoxLayout()
        self.audio_chk = QCheckBox("Record Audio:")
        self.audio_chk.setChecked(True)
        self.audio_chk.setStyleSheet("font-weight: bold;")
        row2.addWidget(self.audio_chk)

        self.mic_combo = QComboBox()
        self.mic_combo.addItems(self.mics if self.mics else ["No Microphone Found"])
        self.mic_combo.setMinimumWidth(200)
        row2.addWidget(self.mic_combo)

        row2.addWidget(QLabel("<b>Auto-Split:</b>"))
        self.split_combo = QComboBox()
        self.split_combo.addItems(["No Limit", "1 Min", "5 Mins", "9 Mins (Default)", "15 Mins", "30 Mins", "60 Mins"])
        self.split_combo.setCurrentIndex(3)
        row2.addWidget(self.split_combo)

        row2.addWidget(QLabel("<b>After Limit:</b>"))
        self.after_combo = QComboBox()
        self.after_combo.addItems(["Start New Recording", "Do Nothing", "Exit App", "Shutdown PC", "Hibernate PC"])
        row2.addWidget(self.after_combo)
        row2.addStretch()
        main_layout.addLayout(row2)

        # Row 3: Folder & Startup
        row3 = QHBoxLayout()
        open_dir_btn = QPushButton("Open Save Folder")
        open_dir_btn.clicked.connect(lambda: os.startfile(self.save_folder))
        row3.addWidget(open_dir_btn)

        chg_dir_btn = QPushButton("Change Folder...")
        chg_dir_btn.clicked.connect(self.change_folder)
        row3.addWidget(chg_dir_btn)

        self.folder_lbl = QLabel(f"Folder: {self.save_folder}")
        self.folder_lbl.setStyleSheet("color: #555555; font-size: 11px;")
        row3.addWidget(self.folder_lbl)
        row3.addStretch()

        self.startup_chk = QCheckBox("Start with Windows")
        self.startup_chk.setChecked(self.is_startup_enabled())
        self.startup_chk.stateChanged.connect(self.toggle_startup)
        row3.addWidget(self.startup_chk)
        main_layout.addLayout(row3)

        # Hardware-accelerated Video Preview Surface
        self.video_label = QLabel("Connecting to camera...")
        self.video_label.setFixedSize(self.preview_w, self.preview_h)
        self.video_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.video_label.setStyleSheet("background-color: #111111; color: #aaaaaa; font-size: 14px;")
        main_layout.addWidget(self.video_label, alignment=Qt.AlignmentFlag.AlignCenter)

    def refresh_devices(self):
        if self.is_recording:
            return
        self.cameras = self.get_dshow_devices(video=True)
        self.mics = self.get_dshow_devices(video=False)
        self.cam_combo.blockSignals(True)
        self.cam_combo.clear()
        self.cam_combo.addItems(self.cameras if self.cameras else ["No Camera Found"])
        self.cam_combo.blockSignals(False)
        self.mic_combo.clear()
        self.mic_combo.addItems(self.mics if self.mics else ["No Microphone Found"])
        self.restart_preview_stream()

    def change_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Select Save Folder", self.save_folder)
        if folder:
            self.save_folder = folder
            self.folder_lbl.setText(f"Folder: {self.save_folder}")

    def update_status_label(self, text, color):
        self.status_lbl.setText(text)
        self.status_lbl.setStyleSheet(f"color: {color}; font-weight: bold;")

    def stop_ffmpeg_proc(self, proc):
        if proc and proc.poll() is None:
            try:
                if proc.stdin:
                    proc.stdin.write(b"q\n")
                    proc.stdin.flush()
                proc.wait(timeout=3)
            except Exception:
                proc.kill()

    def restart_preview_stream(self):
        if not self.is_recording:
            self.start_preview_stream()

    def start_preview_stream(self):
        self.preview_running = False
        self.stop_ffmpeg_proc(self.preview_proc)
        self.preview_proc = None

        if not self.cameras:
            self.signals.status_signal.emit("No Camera Detected", "#dc2626")
            return

        cam_name = self.cam_combo.currentText()
        res = self.res_combo.currentText()
        self.signals.status_signal.emit("Connecting...", "#2563eb")

        cmd = [
            self.ffmpeg_exe,
            "-f", "dshow",
            "-rtbufsize", "100M",
            "-video_size", res,
            "-framerate", "30",
            "-i", f"video={cam_name}",
            "-vf", f"scale={self.preview_w}:{self.preview_h}",
            "-pix_fmt", "rgb24",
            "-f", "rawvideo",
            "pipe:1"
        ]

        self.preview_running = True
        self.preview_proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            stdin=subprocess.PIPE, creationflags=0x08000000
        )
        threading.Thread(target=self._read_preview_pipe, daemon=True).start()

    def _read_preview_pipe(self):
        frame_bytes = self.preview_w * self.preview_h * 3
        first_frame = True
        while self.preview_running and self.preview_proc:
            raw = self.preview_proc.stdout.read(frame_bytes)
            if len(raw) != frame_bytes:
                break
            if first_frame:
                first_frame = False
                self.signals.status_signal.emit(f"Live ({self.res_combo.currentText()})", "#16a34a")
            with self.frame_lock:
                self.latest_rgb_bytes = raw

    def render_preview_frame(self):
        if not self.isVisible():
            return

        if self.is_recording:
            limit_mins = self.get_limit_mins()
            elapsed = time.time() - self.rec_start_time
            if limit_mins > 0 and elapsed >= (limit_mins * 60):
                self.stop_recording(hit_limit=True)
                return

        raw = None
        with self.frame_lock:
            if self.latest_rgb_bytes is not None:
                raw = self.latest_rgb_bytes
                self.latest_rgb_bytes = None

