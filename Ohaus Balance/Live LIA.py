# -*- coding: utf-8 -*-
"""
Created on Fri Oct 10 11:45:20 2025

@author: cgeiger
"""

import serial
import time
import re
import sys
import os
import csv
import threading
import queue
from collections import deque
from matplotlib.figure import Figure
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
from matplotlib.ticker import ScalarFormatter
import tkinter as tk
from tkinter import filedialog, messagebox
import pyvisa
import numpy as np
from scipy.signal import butter, filtfilt

# --- Configuration ---
MAX_DATA_POINTS = 2000
LIA_MAX_POINTS = 2000
PLOT_UPDATE_INTERVAL_MS = 100
LIA_UPDATE_THROTTLE = 5
POWER_SUPPLY_VISA_ADDRESS = 'USB0::0x0957::0xA807::US24M09702::INSTR'

# --- Worker Threads and LIA Functions (No Changes Here) ---
def clean_response(response_bytes):
    try:
        response_str = response_bytes.decode('ascii', errors='ignore')
        weight_match = re.search(r'([-\s]\s*\d+\.\d+)', response_str)
        if weight_match: return float(weight_match.group(1).replace(" ", ""))
        return None
    except (ValueError, IndexError): return None

def data_acquisition_worker(ser, data_queue, stop_event, start_time):
    print("Data acquisition thread started.")
    last_good_weight = None; first_valid_reading_found = False
    while not stop_event.is_set():
        try:
            if not ser.is_open: break
            ser.reset_input_buffer(); ser.write(b'IP\r\n'); response = ser.readline()
            weight = clean_response(response)
            if not first_valid_reading_found:
                if weight is not None and abs(weight) > 1e-9:
                    last_good_weight = weight; current_weight_to_plot = weight
                    first_valid_reading_found = True
                else: continue
            else:
                if weight is not None and abs(weight) > 1e-9:
                    last_good_weight = weight; current_weight_to_plot = weight
                else: current_weight_to_plot = last_good_weight
            elapsed_time = time.perf_counter() - start_time
            data_queue.put((elapsed_time, current_weight_to_plot))
        except serial.SerialException: break
        except Exception: time.sleep(0.1)
    print("Data acquisition thread finished.")

def psu_control_worker(psu, command_queue, stop_event, event_queue, start_time):
    print("PSU control thread started.")
    current_freq = -1.0; last_state = 'off'
    while not stop_event.is_set():
        try:
            cmd, value = command_queue.get_nowait()
            if cmd == 'set_freq': current_freq = value
            elif cmd == 'set_voltage': psu.write(f'VOLT {value}')
        except queue.Empty: pass
        except Exception: pass
        try:
            if current_freq > 0:
                if last_state != 'pulsing': last_state = 'pulsing'
                half_period = 1.0 / (2 * current_freq)
                psu.write('OUTP ON'); event_queue.put((time.perf_counter() - start_time, "Pulse ON")); time.sleep(half_period)
                if command_queue.empty():
                    psu.write('OUTP OFF'); event_queue.put((time.perf_counter() - start_time, "Pulse OFF")); time.sleep(half_period)
            elif current_freq == 0:
                if last_state != 'constant': psu.write('OUTP ON'); last_state = 'constant'
                time.sleep(0.1)
            else:
                if last_state != 'off': psu.write('OUTP OFF'); last_state = 'off'
                time.sleep(0.1)
        except pyvisa.errors.VisaIOError: time.sleep(1)
        except Exception: current_freq = -1.0
    print("PSU control thread finished.")

def generate_dynamic_reference(signal_time, event_times):
    if len(event_times) < 2: return np.zeros_like(signal_time), np.zeros_like(signal_time)
    indices = np.searchsorted(event_times, signal_time, side='right') - 1
    indices = np.clip(indices, 0, len(event_times) - 2)
    t_start = event_times[indices]; t_end = event_times[indices + 1]
    delta_t = t_end - t_start; delta_t[delta_t <= 0] = 1e-9
    progress = (signal_time - t_start) / delta_t
    phase = 2 * np.pi * progress
    return np.sin(phase), np.cos(phase)

def apply_low_pass_filter(data, cutoff_hz, sampling_rate, order=4):
    nyquist = 0.5 * sampling_rate
    normal_cutoff = cutoff_hz / nyquist
    b, a = butter(order, normal_cutoff, btype='low', analog=False)
    return filtfilt(b, a, data)

# --- Main Application Class ---
class App:
    def __init__(self, root):
        self.root = root
        self.root.title("Live Data and Lock-in Analysis")
        self.root.minsize(800, 700)

        # Initialize data storage and threading objects
        self.xs = deque(maxlen=MAX_DATA_POINTS); self.ys = deque(maxlen=MAX_DATA_POINTS)
        self.all_data = []; self.event_tags = []; self.event_times_history = deque(maxlen=200)
        self.lia_xs = deque(maxlen=LIA_MAX_POINTS); self.lia_x_filtered = deque(maxlen=LIA_MAX_POINTS)
        self.lia_y_filtered = deque(maxlen=LIA_MAX_POINTS); self.lia_magnitude = deque(maxlen=LIA_MAX_POINTS)
        self.lia_update_counter = 0
        self.data_queue = queue.Queue(); self.event_queue = queue.Queue()
        self.psu_command_queue = queue.Queue(); self.stop_event = threading.Event()
        self.start_time = time.perf_counter()

        self._setup_hardware()
        self._create_widgets()
        self._start_threads()
        
        self.root.after(PLOT_UPDATE_INTERVAL_MS, self.animate)
        self.root.after(100, self.update_ticker)
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

    def _setup_hardware(self):
        try:
            self.ser = serial.Serial('COM7', 9600, timeout=0.1)
        except serial.SerialException as e:
            messagebox.showerror("Connection Error", f"Could not open port 'COM7'.\n{e}"); self.root.destroy(); sys.exit(1)
        try:
            rm = pyvisa.ResourceManager()
            self.psu = rm.open_resource(POWER_SUPPLY_VISA_ADDRESS)
            self.psu.timeout = 2000; self.psu.write('*RST'); self.psu.write('CURR 100e-3')
        except Exception: self.psu = None

    def _create_widgets(self):
        self.root.columnconfigure(0, weight=1); self.root.rowconfigure(0, weight=1)
        main_frame = tk.Frame(self.root); main_frame.grid(row=0, column=0, sticky="nsew")
        main_frame.columnconfigure(0, weight=1); main_frame.rowconfigure(0, weight=1)

        # --- CORRECTED PLOT CREATION ---
        # Create a Figure object first, then add subplots to it.
        # This is the object-oriented way and avoids the NameError.
        self.fig = Figure(figsize=(10, 8), dpi=100)
        self.ax1 = self.fig.add_subplot(2, 1, 1)
        self.ax2 = self.fig.add_subplot(2, 1, 2, sharex=self.ax1)
        
        self.canvas = FigureCanvasTkAgg(self.fig, master=main_frame)
        self.canvas.get_tk_widget().grid(row=0, column=0, sticky="nsew")
        
        self.time_label = tk.Label(main_frame, text="Time: 0.00s", font=("Helvetica", 10), bg='white')
        self.time_label.place(relx=1.0, rely=0.0, x=-5, y=5, anchor="ne")

        control_frame = tk.Frame(main_frame)
        control_frame.grid(row=1, column=0, sticky="ew", padx=10, pady=5)
        
        tk.Label(control_frame, text="Voltage (V):").grid(row=0, column=0, sticky="w")
        self.volt_entry = tk.Entry(control_frame); self.volt_entry.grid(row=0, column=1, sticky="ew", padx=5)
        self.volt_entry.bind("<Return>", self.submit_voltage)
        tk.Label(control_frame, text="Frequency (Hz):").grid(row=0, column=2, sticky="w", padx=5)
        self.freq_entry = tk.Entry(control_frame); self.freq_entry.grid(row=0, column=3, sticky="ew", padx=5)
        self.freq_entry.bind("<Return>", self.submit_frequency)
        tk.Label(control_frame, text="Event Tag:").grid(row=1, column=0, sticky="w")
        self.event_entry = tk.Entry(control_frame); self.event_entry.grid(row=1, column=1, columnspan=3, sticky="ew", padx=5)
        self.event_entry.bind("<Return>", self.submit_event)
        control_frame.grid_columnconfigure(1, weight=1); control_frame.grid_columnconfigure(3, weight=1)

    def _start_threads(self):
        self.acq_thread = threading.Thread(target=data_acquisition_worker, args=(self.ser, self.data_queue, self.stop_event, self.start_time), daemon=True)
        self.acq_thread.start()
        if self.psu:
            self.psu_thread = threading.Thread(target=psu_control_worker, args=(self.psu, self.psu_command_queue, self.stop_event, self.event_queue, self.start_time), daemon=True)
            self.psu_thread.start()

    def calculate_live_lockin(self):
        if len(self.event_times_history) < 5 or len(self.ys) < 10: return
        signal_time = np.array(self.xs); signal_value = np.array(self.ys)
        event_times = np.array(self.event_times_history)
        signal_value_ac = signal_value - np.mean(signal_value)
        avg_period = np.mean(np.diff(event_times))
        if avg_period <= 0: return
        signal_hz = 1 / avg_period; cutoff_hz = max(signal_hz / 10.0, 0.001)
        ref_sin, ref_cos = generate_dynamic_reference(signal_time, event_times)
        x_channel = signal_value_ac * ref_sin; y_channel = signal_value_ac * ref_cos
        sampling_rate = 1 / np.mean(np.diff(signal_time))
        if sampling_rate <= 0: return
        x_filtered = apply_low_pass_filter(x_channel, cutoff_hz, sampling_rate)
        y_filtered = apply_low_pass_filter(y_channel, cutoff_hz, sampling_rate)
        magnitude = 2 * np.sqrt(x_filtered**2 + y_filtered**2)
        self.lia_xs.extend(signal_time); self.lia_x_filtered.extend(x_filtered)
        self.lia_y_filtered.extend(y_filtered); self.lia_magnitude.extend(magnitude)

    def animate(self):
        new_data_received = False
        while not self.data_queue.empty():
            try: t, w = self.data_queue.get_nowait(); self.xs.append(t); self.ys.append(w); self.all_data.append((t, w)); new_data_received = True
            except queue.Empty: break
        while not self.event_queue.empty():
            try: 
                t, tag = self.event_queue.get_nowait(); self.event_tags.append((t, tag))
                if tag == 'Pulse ON': self.event_times_history.append(t)
            except queue.Empty: break
        
        self.lia_update_counter += 1
        if new_data_received and self.lia_update_counter % LIA_UPDATE_THROTTLE == 0:
            self.calculate_live_lockin()

        if not self.ys: self.root.after(PLOT_UPDATE_INTERVAL_MS, self.animate); return

        self.ax1.clear(); self.ax1.plot(list(self.xs), list(self.ys))
        self.ax1.set_title('Live Balance Reading'); self.ax1.set_ylabel('Weight (g)')
        formatter = ScalarFormatter(useOffset=False); formatter.set_scientific(False)
        self.ax1.yaxis.set_major_formatter(formatter)
        if self.event_tags:
            y_min, y_max = self.ax1.get_ylim(); self.ax1.margins(y=0.15)
            for t, text in self.event_tags:
                if self.xs and self.xs[0] <= t <= self.xs[-1]:
                    self.ax1.axvline(x=t, color='k', linestyle='--', linewidth=0.8)
                    self.ax1.text(t, y_max, text, rotation=0, va='top', ha='center',
                                  bbox=dict(boxstyle='round', facecolor='gold', alpha=0.7), fontsize=8)
        self.ax1.grid(True)

        self.ax2.clear()
        if self.lia_magnitude:
            self.ax2.plot(list(self.lia_xs), list(self.lia_x_filtered), label='Filtered X', alpha=0.7)
            self.ax2.plot(list(self.lia_xs), list(self.lia_y_filtered), label='Filtered Y', alpha=0.7)
            self.ax2.plot(list(self.lia_xs), list(self.lia_magnitude), label='Magnitude (R)', color='k', linewidth=2)
            if len(self.lia_magnitude) > 50:
                stable_mean = np.mean(list(self.lia_magnitude)[-50:])
                self.ax2.axhline(stable_mean, color='r', linestyle='--', label=f'Mean: {stable_mean:.4f} g')
        self.ax2.set_title('Live Lock-in Analysis'); self.ax2.set_ylabel('Recovered Mass (g)')
        self.ax2.set_xlabel('Time (seconds)'); self.ax2.legend(loc='upper left'); self.ax2.grid(True)

        self.fig.tight_layout()
        self.canvas.draw()
        self.root.after(PLOT_UPDATE_INTERVAL_MS, self.animate)

    def update_ticker(self):
        elapsed_time = time.perf_counter() - self.start_time
        self.time_label.config(text=f"Time: {elapsed_time:.2f}s")
        self.root.after(100, self.update_ticker)
        
    def submit_voltage(self, event=None):
        text = self.volt_entry.get(); text_lower = text.strip().lower()
        if text_lower == 'on': self.psu_command_queue.put(('set_freq', 0.0))
        elif text_lower == 'off': self.psu_command_queue.put(('set_freq', -1.0))
        else:
            try:
                voltage = float(re.sub(r'[vV]', '', text_lower).strip())
                self.psu_command_queue.put(('set_voltage', voltage))
                self.event_queue.put((time.perf_counter() - self.start_time, f"Set V = {voltage}V"))
            except ValueError: print(f"Invalid voltage input: '{text}'")
        self.volt_entry.delete(0, tk.END)

    def submit_frequency(self, event=None):
        text = self.freq_entry.get(); text_lower = text.strip().lower()
        if text_lower in ('stop', 'off'): new_freq = -1.0
        else:
            try: new_freq = float(re.sub(r'[hzHZ]', '', text_lower).strip())
            except ValueError: print(f"Invalid frequency input: '{text}'"); self.freq_entry.delete(0, tk.END); return
        self.psu_command_queue.put(('set_freq', new_freq))
        self.event_queue.put((time.perf_counter() - self.start_time, f"Set Freq = {new_freq}Hz"))
        self.freq_entry.delete(0, tk.END)

    def submit_event(self, event=None):
        text = self.event_entry.get()
        if text.strip(): self.event_queue.put((time.perf_counter() - self.start_time, text.strip()))
        self.event_entry.delete(0, tk.END)
        
    def on_close(self):
        if self.stop_event.is_set(): return
        self.stop_event.set()
        if self.ser and self.ser.is_open: self.ser.close()
        if self.psu:
            try: self.psu.write('OUTP OFF'); self.psu.close()
            except Exception: pass
        self.save_data_with_gui(); self.root.quit(); self.root.destroy()
        print("Script finished.")
        
    def save_data_with_gui(self):
        if not self.all_data: return
        if messagebox.askyesno("Save Data", "Would you like to save the collected data?"):
            try: script_dir = os.path.dirname(os.path.abspath(sys.argv[0]))
            except: script_dir = os.getcwd()
            default_filename = f"balance_data_{time.strftime('%Y-%m-%d_%H-%M-%S')}.csv"
            filename = filedialog.asksaveasfilename(parent=self.root, initialdir=script_dir,
                initialfile=default_filename, defaultextension=".csv",
                filetypes=[("CSV files", "*.csv"), ("All files", "*.*")])
            if filename:
                log = sorted([{'t': t, 'w': w, 'e': ''} for t, w in self.all_data] + 
                             [{'t': t, 'w': '', 'e': e} for t, e in self.event_tags], 
                             key=lambda x: x['t'])
                try:
                    with open(filename, 'w', newline='') as f:
                        writer = csv.writer(f); writer.writerow(['Time (s)', 'Weight (g)', 'Event'])
                        for entry in log: writer.writerow([entry['t'], entry_['w'], entry['e']])
                    print(f"Data successfully saved to '{filename}'.")
                except IOError as e: messagebox.showerror("Error", f"Could not save file:\n{e}")

if __name__ == '__main__':
    root = tk.Tk()
    app = App(root)
    root.mainloop()