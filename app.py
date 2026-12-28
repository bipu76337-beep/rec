    def refresh_devices(self):
        if self.is_recording:
            return
        self.cameras, self.mics = self.get_ffmpeg_dshow_devices()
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
        t_prev = getattr(threading, "Thread")(target=self.read_preview_pipe, daemon=True)
        t_prev.start()

    def read_preview_pipe(self):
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

        if raw is not None:
            qimg = QImage(raw, self.preview_w, self.preview_h, self.preview_w * 3, QImage.Format.Format_RGB888)
            self.video_label.setPixmap(QPixmap.fromImage(qimg))

    def get_limit_mins(self):
        val = self.split_combo.currentText()
        if "No Limit" in val:
            return 0
        return int(val.split()[0])

    def toggle_recording(self):
        if self.is_recording:
            self.stop_recording(hit_limit=False)
        else:
            self.start_recording()

    def start_recording(self):
        if self.is_recording or not self.cameras:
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

        self.preview_running = False
        self.stop_ffmpeg_proc(self.preview_proc)
        self.preview_proc = None

        cam_name = self.cam_combo.currentText()
        res = self.res_combo.currentText()
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_mp4 = os.path.join(self.save_folder, f"rec_{timestamp}.mp4")

        use_audio = self.audio_chk.isChecked() and bool(self.mics)
        if use_audio:
            mic_name = self.mic_combo.currentText()
            dshow_input = f"video={cam_name}:audio={mic_name}"
        else:
            dshow_input = f"video={cam_name}"

        cmd = [
            self.ffmpeg_exe,
            "-f", "dshow",
            "-rtbufsize", "256M",
            "-video_size", res,
            "-framerate", "30",
            "-i", dshow_input,
            "-map", "0:v",
        ]
        if use_audio:
            cmd += ["-map", "0:a", "-c:a", "aac", "-b:a", "192k"]

        cmd += [
            "-c:v", "libx264",
            "-preset", "ultrafast",
            "-crf", "20",
            "-pix_fmt", "yuv420p",
            out_mp4,
            "-map", "0:v",
            "-vf", f"scale={self.preview_w}:{self.preview_h}",
            "-pix_fmt", "rgb24",
            "-f", "rawvideo",
            "pipe:1"
        ]

        self.is_recording = True
        self.rec_start_time = time.time()
        self.preview_running = True
        self.rec_btn.setText("■ Stop Recording (F12)")
        self.rec_btn.setStyleSheet("background-color: #333333; color: white; font-weight: bold; padding: 6px 14px;")
        self.signals.status_signal.emit("● Recording...", "#dc2626")
        self.update_tray_icon()

        self.record_proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            stdin=subprocess.PIPE, creationflags=0x08000000
        )
        t_rec = getattr(threading, "Thread")(target=self.read_record_preview_pipe, daemon=True)
        t_rec.start()

    def read_record_preview_pipe(self):
        frame_bytes = self.preview_w * self.preview_h * 3
        while self.preview_running and self.record_proc:
            raw = self.record_proc.stdout.read(frame_bytes)
            if len(raw) != frame_bytes:
                break
            with self.frame_lock:
                self.latest_rgb_bytes = raw

    def stop_recording(self, hit_limit=False):
        if not self.is_recording:
            return
        self.is_recording = False
        self.preview_running = False
        self.stop_ffmpeg_proc(self.record_proc)
        self.record_proc = None

        self.rec_btn.setText("● Start Recording (F12)")
        self.rec_btn.setStyleSheet("background-color: #dc2626; color: white; font-weight: bold; padding: 6px 14px;")
        self.signals.status_signal.emit("Saved! Ready", "#16a34a")
        self.update_tray_icon()

        if hit_limit:
            act = self.after_combo.currentText()
            if "Start New" in act:
                self.start_recording()
                return
            elif "Exit" in act:
                self.quit_app()
                return
            elif "Shutdown" in act:
                os.system("shutdown /s /t 5")
                return
            elif "Hibernate" in act:
                os.system("shutdown /h")
                return

        self.start_preview_stream()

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
        self.preview_running = False
        self.stop_ffmpeg_proc(self.record_proc)
        self.stop_ffmpeg_proc(self.preview_proc)
        if self.tray_icon:
            self.tray_icon.stop()
        os._exit(0)


        if self.tray_icon:
            self.tray_icon.stop()
        os._exit(0)

    def render_preview_frame(self):
        if not self.isVisible():
            return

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
