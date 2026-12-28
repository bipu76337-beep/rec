import os
import re
import sys
import time
import winreg
import traceback
import subprocess
import threading
from datetime import datetime

try:
    import cv2
    import numpy as np
    from PyQt6.QtWidgets import (
        QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
        QLabel, QComboBox, QPushButton, QCheckBox, QFileDialog
    )
    from PyQt6.QtCore import Qt, QTimer, pyqtSignal, QObject
    from PyQt6.QtGui import QImage, QPixmap

    import pystray
    from PIL import Image, ImageDraw
    import keyboard
    import imageio_ffmpeg
except Exception:
    with open("crash_log.txt", "w") as f:
        f.write(traceback.format_exc())
    sys.exit(1)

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
        self.record_proc = None
        self.cam_running = True
        self.cap = None
        self.connect_gen = 0
        self.latest_frame = None
        self.rec_start_time = 0

        self.preview_w = 854
        self.preview_h = 480

        self.signals = SignalBus()
        self.signals.toggle_rec_signal.connect(self.toggle_recording)
        self.signals.show_win_signal.connect(self.restore_window)
        self.signals.status_signal.connect(self.update_status_label)

        self.cameras, self.mics = self.get_devices()
        self.init_ui()
        self.open_camera()

        try:
            keyboard.add_hotkey("F12", lambda: self.signals.toggle_rec_signal.emit())
        except Exception:
            pass

        self.tray_icon = None
        getattr(threading, "Thread")(target=self.run_tray, daemon=True).start()
        getattr(threading, "Thread")(target=self.capture_worker, daemon=True).start()

        self.ui_timer = QTimer()
        self.ui_timer.timeout.connect(self.render_preview_frame)
        self.ui_timer.start(30)

    def get_devices(self):
        cams, mics = [], []
        try:
            cmd = [self.ffmpeg_exe, "-list_devices", "true", "-f", "dshow", "-i", "dummy"]
            res = subprocess.run(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="ignore", creationflags=0x08000000
            )
            for line in res.stderr.splitlines():
                m_vid = re.search(r'"([^"]+)"\s*\(video\)', line)
                if m_vid and m_vid.group(1) not in cams:
                    cams.append(m_vid.group(1))
                m_aud = re.search(r'"([^"]+)"\s*\(audio\)', line)
                if m_aud and m_aud.group(1) not in mics:
                    mics.append(m_aud.group(1))
        except Exception:
            pass
        return cams, mics

    def init_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QVBoxLayout(central)
        main_layout.setContentsMargins(12, 10, 12, 12)
        main_layout.setSpacing(8)

        row1 = QHBoxLayout()
        row1.addWidget(QLabel("<b>Camera:</b>"))
        self.cam_combo = QComboBox()
        self.cam_combo.addItems(self.cameras if self.cameras else ["Camera 0", "Camera 1", "Camera 2"])
        for i, c in enumerate(self.cameras):
            if "gopro" in c.lower():
                self.cam_combo.setCurrentIndex(i)
                break
        self.cam_combo.setMinimumWidth(210)
        self.cam_combo.currentIndexChanged.connect(self.open_camera)
        row1.addWidget(self.cam_combo)

        refresh_btn = QPushButton("↻")
        refresh_btn.setFixedWidth(30)
        refresh_btn.clicked.connect(self.refresh_devices)
        row1.addWidget(refresh_btn)

        row1.addWidget(QLabel("<b>Res:</b>"))
        self.res_combo = QComboBox()
        self.res_combo.addItems(["Auto (Native)", "1920x1080", "1280x720", "640x480"])
        self.res_combo.currentIndexChanged.connect(self.open_camera)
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

        self.video_label = QLabel("Connecting to camera...")
        self.video_label.setFixedSize(self.preview_w, self.preview_h)
        self.video_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.video_label.setStyleSheet("background-color: #111111; color: #aaaaaa; font-size: 14px;")
        main_layout.addWidget(self.video_label, alignment=Qt.AlignmentFlag.AlignCenter)
