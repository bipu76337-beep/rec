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
    from cv2_enumerate_cameras import enumerate_cameras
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
        self.cam_map = {}
        try:
            for cam_info in enumerate_cameras(cv2.CAP_MSMF):
                if cam_info.name not in self.cam_map:
                    self.cam_map[cam_info.name] = (cam_info.index, cv2.CAP_MSMF)
                    cams.append(cam_info.name)
            for cam_info in enumerate_cameras(cv2.CAP_DSHOW):
                if cam_info.name not in self.cam_map:
                    self.cam_map[cam_info.name] = (cam_info.index, cv2.CAP_DSHOW)
                    cams.append(cam_info.name)
        except Exception:
            pass
        try:
            cmd = [self.ffmpeg_exe, "-list_devices", "true", "-f", "dshow", "-i", "dummy"]
            res = subprocess.run(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="ignore", creationflags=0x08000000
            )
            for line in res.stderr.splitlines():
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

    def get_devices(self):
        cams, mics = [], []
        self.cam_map = {}
        try:
            for cam_info in enumerate_cameras(cv2.CAP_MSMF):
                if cam_info.name not in self.cam_map:
                    self.cam_map[cam_info.name] = (cam_info.index, cv2.CAP_MSMF)
                    cams.append(cam_info.name)
            for cam_info in enumerate_cameras(cv2.CAP_DSHOW):
                if cam_info.name not in self.cam_map:
                    self.cam_map[cam_info.name] = (cam_info.index, cv2.CAP_DSHOW)
                    cams.append(cam_info.name)
        except Exception:
            pass
        try:
            cmd = [self.ffmpeg_exe, "-list_devices", "true", "-f", "dshow", "-i", "dummy"]
            res = subprocess.run(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="ignore", creationflags=0x08000000
            )
            for line in res.stderr.splitlines():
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

    def refresh_devices(self):
        if self.is_recording:
            return
        prev_cam = self.cam_combo.currentText()
        prev_mic = self.mic_combo.currentText()
        self.cameras, self.mics = self.get_devices()

        self.cam_combo.blockSignals(True)
        self.cam_combo.clear()
        self.cam_combo.addItems(self.cameras if self.cameras else ["Camera 0", "Camera 1", "Camera 2"])
        if prev_cam in self.cameras:
            self.cam_combo.setCurrentText(prev_cam)
        self.cam_combo.blockSignals(False)

        self.mic_combo.clear()
        self.mic_combo.addItems(self.mics if self.mics else ["No Microphone Found"])
        if prev_mic in self.mics:
            self.mic_combo.setCurrentText(prev_mic)

        self.open_camera()

    def change_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Select Save Folder", self.save_folder)
        if folder:
            self.save_folder = folder
            self.folder_lbl.setText(f"Folder: {self.save_folder}")

    def update_status_label(self, text, color):
        self.status_lbl.setText(text)
        self.status_lbl.setStyleSheet(f"color: {color}; font-weight: bold;")

    def open_camera(self):
        if self.is_recording:
            return
        self.connect_gen += 1
        gen = self.connect_gen

        old_cap = self.cap
        self.cap = None
        self.latest_frame = None

        cam_idx = self.cam_combo.currentIndex()
        cam_name = self.cam_combo.currentText()
        res = self.res_combo.currentText()
        self.signals.status_signal.emit("Connecting...", "#2563eb")
        self.video_label.setText(f"Connecting to {cam_name}...")
        getattr(threading, "Thread")(target=self._connect_worker, args=(gen, cam_idx, cam_name, res, old_cap), daemon=True).start()

    def _connect_worker(self, gen, cam_idx, cam_name, res, old_cap=None):
        if old_cap is not None:
            try:
                old_cap.release()
            except Exception:
                pass
            time.sleep(0.15)
        real_idx, real_backend = self.cam_map.get(cam_name, (cam_idx, cv2.CAP_MSMF))
        chosen_cap = None
        for backend in [real_backend, cv2.CAP_MSMF, cv2.CAP_DSHOW]:
            if gen != self.connect_gen:
                return
            cap = cv2.VideoCapture(real_idx, backend)
            if cap.isOpened():
                if res != "Auto (Native)":
                    w, h = map(int, res.split("x"))
                    cap.set(cv2.CAP_PROP_FRAME_WIDTH, w)
                    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, h)
                cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
                for _ in range(3):
                    ret, frame = cap.read()
                    if ret and frame is not None and frame.size > 0:
                        break
                    time.sleep(0.1)
                if ret and frame is not None and frame.size > 0:
                    chosen_cap = cap
                    self.latest_frame = frame
                    break
            cap.release()

        if gen != self.connect_gen:
            if chosen_cap:
                chosen_cap.release()
            return

        if chosen_cap is not None:
            h, w = self.latest_frame.shape[:2]
            self.cap = chosen_cap
            self.signals.status_signal.emit(f"Live ({w}x{h})", "#16a34a")
        else:
            self.signals.status_signal.emit("Camera inactive (open GoPro/Canon app)", "#dc2626")

    def capture_worker(self):
        while self.cam_running:
            cap_ref = self.cap
            if cap_ref is not None and cap_ref.isOpened():
                ret, frame = cap_ref.read()
                if ret and frame is not None and frame.size > 0:
                    self.latest_frame = frame
                    if self.is_recording and self.record_proc and self.record_proc.stdin:
                        try:
                            self.record_proc.stdin.write(frame.tobytes())
                        except Exception:
                            pass
                else:
                    time.sleep(0.01)
            else:
                time.sleep(0.02)

    def render_preview_frame(self):
        if self.is_recording:
            limit_mins = self.get_limit_mins()
            if limit_mins > 0 and (time.time() - self.rec_start_time) >= (limit_mins * 60):
                self.stop_recording(hit_limit=True)
                return

        if not self.isVisible():
            return

        frame = self.latest_frame
        if frame is not None:
            self.latest_frame = None
            small = frame[::2, ::2]
            resized = cv2.resize(small, (self.preview_w, self.preview_h), interpolation=cv2.INTER_NEAREST)
            rgb = cv2.cvtColor(resized, cv2.COLOR_BGR2RGB)
            qimg = QImage(rgb.data, self.preview_w, self.preview_h, self.preview_w * 3, QImage.Format.Format_RGB888)
            self.video_label.setPixmap(QPixmap.fromImage(qimg))

    def get_limit_mins(self):
        val = self.split_combo.currentText()
        return 0 if "No Limit" in val else int(val.split()[0])

    def toggle_recording(self):
        if self.is_recording:
            self.stop_recording(hit_limit=False)
        else:
            self.start_recording()

    def start_recording(self):
        if self.is_recording or self.cap is None or not self.cap.isOpened():
            return

        w = int(self.cap.get(cv2.CAP_PROP_FRAME_WIDTH)) or 1920
        h = int(self.cap.get(cv2.CAP_PROP_FRAME_HEIGHT)) or 1080
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_mp4 = os.path.join(self.save_folder, f"rec_{timestamp}.mp4")

        use_audio = self.audio_chk.isChecked() and bool(self.mics)
        cmd = [
            self.ffmpeg_exe, "-y",
            "-f", "rawvideo", "-pix_fmt", "bgr24",
            "-s", f"{w}x{h}", "-r", "30", "-i", "pipe:0"
        ]
        if use_audio:
            mic_name = self.mic_combo.currentText()
            cmd += ["-f", "dshow", "-i", f"audio={mic_name}", "-c:a", "aac", "-b:a", "192k"]

        cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "20", "-pix_fmt", "yuv420p", out_mp4]

        self.record_proc = subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, creationflags=0x08000000
        )
        self.is_recording = True
        self.rec_start_time = time.time()
        self.rec_btn.setText("■ Stop Recording (F12)")
        self.rec_btn.setStyleSheet("background-color: #333333; color: white; font-weight: bold; padding: 6px 14px;")
        self.signals.status_signal.emit("● Recording...", "#dc2626")
        self.update_tray_icon()

    def stop_recording(self, hit_limit=False):
        if not self.is_recording:
            return
        self.is_recording = False
        if self.record_proc:
            try:
                self.record_proc.stdin.close()
                self.record_proc.wait(timeout=4)
            except Exception:
                self.record_proc.kill()
            self.record_proc = None

        self.rec_btn.setText("● Start Recording (F12)")
        self.rec_btn.setStyleSheet("background-color: #dc2626; color: white; font-weight: bold; padding: 6px 14px;")
        self.signals.status_signal.emit("Saved! Ready", "#16a34a")
        self.update_tray_icon()

        if hit_limit:
            act = self.after_combo.currentText()
            if "Start New" in act:
                self.start_recording()
            elif "Exit" in act:
                self.quit_app()
            elif "Shutdown" in act:
                os.system("shutdown /s /t 5")
            elif "Hibernate" in act:
                os.system("shutdown /h")

    def closeEvent(self, event):
        event.ignore()
        self.hide()

    def restore_window(self):
        self.show()
        self.raise_()
        self.activateWindow()

    def create_icon_image(self, recording=False):
        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        color = (220, 38, 38, 255) if recording else (22, 163, 74, 255)
        draw.ellipse((6, 6, 58, 58), fill=color)
        return img

    def update_tray_icon(self):
        if self.tray_icon:
            self.tray_icon.icon = self.create_icon_image(self.is_recording)
            self.tray_icon.update_menu()

    def run_tray(self):
        menu = pystray.Menu(
            pystray.MenuItem("Open Window", lambda: self.signals.show_win_signal.emit(), default=True),
            pystray.MenuItem(
                lambda item: "Stop Recording (F12)" if self.is_recording else "Start Recording (F12)",
                lambda: self.signals.toggle_rec_signal.emit()
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit", self.quit_app)
        )
        self.tray_icon = pystray.Icon("SmoothRecorder", self.create_icon_image(False), "Webcam Recorder", menu)
        self.tray_icon.run()

    def is_startup_enabled(self):
        try:
            key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0, winreg.KEY_READ)
            winreg.QueryValueEx(key, "GoProSmoothRecorder")
            winreg.CloseKey(key)
            return True
        except Exception:
            return False

    def toggle_startup(self):
        key_path = r"Software\Microsoft\Windows\CurrentVersion\Run"
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_ALL_ACCESS)
        if self.startup_chk.isChecked():
            winreg.SetValueEx(key, "GoProSmoothRecorder", 0, winreg.REG_SZ, f'"{sys.executable}"')
        else:
            try:
                winreg.DeleteValue(key, "GoProSmoothRecorder")
            except Exception:
                pass
        winreg.CloseKey(key)

    def quit_app(self, icon=None, item=None):
        self.cam_running = False
        self.is_recording = False
        if self.record_proc:
            self.record_proc.kill()
        if self.cap:
            getattr(threading, "Thread")(target=self.cap.release, daemon=True).start()
        if self.tray_icon:
            self.tray_icon.stop()
        os._exit(0)

if __name__ == "__main__":
    try:
        app = QApplication(sys.argv)
        app.setQuitOnLastWindowClosed(False)
        win = SmoothRecorderApp()
        win.show()
        sys.exit(app.exec())
    except Exception:
        with open("crash_log.txt", "w") as f:
            f.write(traceback.format_exc())
