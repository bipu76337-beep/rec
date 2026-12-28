import cv2
import tkinter as tk
from tkinter import ttk, messagebox
from PIL import Image, ImageTk
from datetime import datetime
import os

class GoProRecorderApp:
    def __init__(self, root):
        self.root = root
        self.root.title("GoPro Webcam Recorder")
        self.root.geometry("850x620")
        self.root.resizable(False, False)

        self.cap = None
        self.is_recording = False
        self.video_writer = None
        self.camera_index = 0
        self.output_dir = "recordings"
        os.makedirs(self.output_dir, exist_ok=True)

        self.setup_ui()
        self.start_camera(self.camera_index)
        self.update_frame()

    def setup_ui(self):
        control_frame = tk.Frame(self.root, pady=10)
        control_frame.pack(fill=tk.X)

        tk.Label(control_frame, text="Camera Index:").pack(side=tk.LEFT, padx=(15, 5))
        self.cam_selector = ttk.Combobox(control_frame, values=[0, 1, 2, 3], width=5, state="readonly")
        self.cam_selector.current(0)
        self.cam_selector.pack(side=tk.LEFT, padx=5)
        self.cam_selector.bind("<<ComboboxSelected>>", self.change_camera)

        self.record_btn = tk.Button(
            control_frame, text="● Start Recording", bg="#d9534f", fg="white",
            font=("Segoe UI", 10, "bold"), width=18, command=self.toggle_recording
        )
        self.record_btn.pack(side=tk.LEFT, padx=20)

        self.status_label = tk.Label(control_frame, text="Status: Ready", font=("Segoe UI", 10))
        self.status_label.pack(side=tk.LEFT, padx=10)

        self.video_label = tk.Label(self.root, bg="black", width=800, height=450)
        self.video_label.pack(pady=10)

    def start_camera(self, index):
        if self.cap is not None:
            self.cap.release()
        
        self.cap = cv2.VideoCapture(index, cv2.CAP_DSHOW)
        self.cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1920)
        self.cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 1080)
        self.cap.set(cv2.CAP_PROP_FPS, 30)

        if not self.cap.isOpened():
            self.status_label.config(text=f"Status: Camera {index} not found", fg="red")
        else:
            self.status_label.config(text=f"Status: Connected (Cam {index})", fg="green")

    def change_camera(self, event):
        if self.is_recording:
            messagebox.showwarning("Warning", "Stop recording before switching cameras.")
            self.cam_selector.current(self.camera_index)
            return
        self.camera_index = int(self.cam_selector.get())
        self.start_camera(self.camera_index)

    def toggle_recording(self):
        if not self.is_recording:
            if self.cap is None or not self.cap.isOpened():
                messagebox.showerror("Error", "No active camera detected.")
                return

            width = int(self.cap.get(cv2.CAP_PROP_FRAME_WIDTH))
            height = int(self.cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
            fps = 30.0
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            filename = os.path.join(self.output_dir, f"gopro_rec_{timestamp}.mp4")

            fourcc = cv2.VideoWriter_fourcc(*'mp4v')
            self.video_writer = cv2.VideoWriter(filename, fourcc, fps, (width, height))

            self.is_recording = True
            self.record_btn.config(text="■ Stop Recording", bg="#333333")
            self.status_label.config(text=f"Recording: {filename}", fg="red")
        else:
            self.is_recording = False
            if self.video_writer:
                self.video_writer.release()
                self.video_writer = None
            self.record_btn.config(text="● Start Recording", bg="#d9534f")
            self.status_label.config(text="Status: Saved to /recordings", fg="green")

    def update_frame(self):
        if self.cap is not None and self.cap.isOpened():
            ret, frame = self.cap.read()
            if ret:
                if self.is_recording and self.video_writer is not None:
                    self.video_writer.write(frame)

                preview = cv2.resize(frame, (800, 450))
                cv2image = cv2.cvtColor(preview, cv2.COLOR_BGR2RGB)
                img = Image.fromarray(cv2image)
                imgtk = ImageTk.PhotoImage(image=img)
                self.video_label.imgtk = imgtk
                self.video_label.configure(image=imgtk)

        self.root.after(15, self.update_frame)

    def on_closing(self):
        self.is_recording = False
        if self.video_writer:
            self.video_writer.release()
        if self.cap:
            self.cap.release()
        self.root.destroy()

if __name__ == "__main__":
    root = tk.Tk()
    app = GoProRecorderApp(root)
    root.protocol("WM_DELETE_WINDOW", app.on_closing)
    root.mainloop()
