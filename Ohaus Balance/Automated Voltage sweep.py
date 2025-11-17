# -*- coding: utf-8 -*-
"""
Created on Fri Oct 10 14:42:26 2025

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

# --- Main Configuration ---
MAX_DATA_POINTS = 2000
PLOT_UPDATE_INTERVAL_MS = 100
POWER_SUPPLY_VISA_ADDRESS = 'USB0::0x0957::0xA807::US24M09702::INSTR'

# --- SWEEP CONFIGURATION ---
SWEEP_ENABLED = True
PULSE_FREQUENCY_HZ = 0.05
DWELL_TIME_SECONDS = 1000
NUM_VOLTAGE_STEPS = 50

# *** MODIFIED LINE: Sweep now goes from High to Low ***
# By swapping the start and stop points, the array is generated in descending order.
VOLTAGE_STEPS = np.logspace(np.log10(30), np.log10(10), NUM_VOLTAGE_STEPS)


# --- Worker Threads ---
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

def voltage_sweep_worker(app, psu_command_queue, event_queue, stop_event, start_time):
    """Automates the voltage sweep and triggers shutdown on completion."""
    print("\n--- Starting Automated Voltage Sweep ---")
    print(f"Pulse Frequency: {PULSE_FREQUENCY_HZ} Hz")
    print(f"Dwell Time per Step: {DWELL_TIME_SECONDS} s")
    print("Voltage Steps (V):")
    print([float(f'{v:.2f}') for v in VOLTAGE_STEPS])
    print("--------------------------------------\n")

    time.sleep(2)
    psu_command_queue.put(('set_freq', PULSE_FREQUENCY_HZ))
    event_queue.put((time.perf_counter() - start_time, f"Sweep: Set Freq = {PULSE_FREQUENCY_HZ}Hz"))

    for voltage in VOLTAGE_STEPS:
        if stop_event.is_set():
            print("Sweep interrupted by user shutdown."); break

        event_text = f"Sweep: Set V = {voltage:.2f}V"
        print(event_text)
        event_queue.put((time.perf_counter() - start_time, event_text))
        psu_command_queue.put(('set_voltage', voltage))
        stop_event.wait(timeout=DWELL_TIME_SECONDS)

    if not stop_event.is_set():
        print("\n--- Sweep Complete ---")
        event_queue.put((time.perf_counter() - start_time, "Sweep Complete"))
        psu_command_queue.put(('set_freq', -1.0))
        print("Sweep finished. Triggering automatic save and close...")
        app.root.after(1000, app.on_close)
    
    print("Voltage sweep thread finished.")


# --- Main Application Class ---
class App:
    def __init__(self, root):
        self.root = root
        self.root.title("Live Data Plotter - Automated Sweep Mode" if SWEEP_ENABLED else "Live Data Plotter - Manual Mode")
        self.root.minsize(800, 600)

        # Initialize data storage and threading objects
        self.xs = deque(maxlen=MAX_DATA_POINTS); self.ys = deque(maxlen=MAX_DATA_POINTS)
        self.all_data = []; self.event_tags = []
        self.data_queue = queue.Queue(); self.event_queue = queue.Queue()
        self.psu_command_queue = queue.Queue(); self.stop_event = threading.Event()
        self.start_time = time.perf_counter()
        self.ser = None; self.psu = None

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
            print(f"Connected to PSU: {self.psu.query('*IDN?').strip()}")
        except Exception as e:
            print(f"Warning: Could not connect to PSU. {e}"); self.psu = None

    def _create_widgets(self):
        self.root.columnconfigure(0, weight=1); self.root.rowconfigure(0, weight=1)
        main_frame = tk.Frame(self.root); main_frame.grid(row=0, column=0, sticky="nsew")
        main_frame.columnconfigure(0, weight=1); main_frame.rowconfigure(0, weight=1)

        self.fig = Figure(figsize=(10, 6), dpi=100)
        self.ax = self.fig.add_subplot(111)
        self.canvas = FigureCanvasTkAgg(self.fig, master=main_frame)
        self.canvas.get_tk_widget().grid(row=0, column=0, sticky="nsew")
        
        self.time_label = tk.Label(main_frame, text="Time: 0.00s", font=("Helvetica", 10))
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
        
        if SWEEP_ENABLED:
            self.volt_entry.config(state=tk.DISABLED, background='#f0f0f0')
            self.freq_entry.config(state=tk.DISABLED, background='#f0f0f0')
            self.freq_entry.insert(0, f"{PULSE_FREQUENCY_HZ} Hz (Sweep Active)")

    def _start_threads(self):
        self.acq_thread = threading.Thread(target=data_acquisition_worker, args=(self.ser, self.data_queue, self.stop_event, self.start_time), daemon=True)
        self.acq_thread.start()
        if self.psu:
            self.psu_thread = threading.Thread(target=psu_control_worker, args=(self.psu, self.psu_command_queue, self.stop_event, self.event_queue, self.start_time), daemon=True)
            self.psu_thread.start()
            if SWEEP_ENABLED:
                self.sweep_thread = threading.Thread(target=voltage_sweep_worker, args=(self, self.psu_command_queue, self.event_queue, self.stop_event, self.start_time), daemon=True)
                self.sweep_thread.start()

    def animate(self):
        while not self.data_queue.empty():
            try: t, w = self.data_queue.get_nowait(); self.xs.append(t); self.ys.append(w); self.all_data.append((t, w))
            except queue.Empty: break
        while not self.event_queue.empty():
            try: self.event_tags.append(self.event_queue.get_nowait())
            except queue.Empty: break
        
        if not self.ys: self.root.after(PLOT_UPDATE_INTERVAL_MS, self.animate); return

        self.ax.clear(); self.ax.plot(list(self.xs), list(self.ys))
        self.ax.set_title('Ohaus Balance Live Reading & PSU Control'); self.ax.set_ylabel('Weight (g)'); self.ax.set_xlabel('Time (seconds)')
        formatter = ScalarFormatter(useOffset=False); formatter.set_scientific(False); self.ax.yaxis.set_major_formatter(formatter)
        if self.event_tags:
            y_min, y_max = self.ax.get_ylim(); self.ax.margins(y=0.15)
            for t, text in self.event_tags:
                if self.xs and self.xs[0] <= t <= self.xs[-1]:
                    self.ax.axvline(x=t, color='k', linestyle='--', linewidth=1)
                    self.ax.text(t, y_max, text, rotation=0, va='top', ha='center', bbox=dict(boxstyle='round', facecolor='gold', alpha=0.7))
        self.canvas.draw(); self.root.after(PLOT_UPDATE_INTERVAL_MS, self.animate)

    def update_ticker(self):
        elapsed_time = time.perf_counter() - self.start_time
        self.time_label.config(text=f"Time: {elapsed_time:.2f}s")
        self.root.after(100, self.update_ticker)

    def submit_voltage(self, event=None):
        if SWEEP_ENABLED: return
        # Logic for manual voltage submission...
        pass 

    def submit_frequency(self, event=None):
        if SWEEP_ENABLED: return
        # Logic for manual frequency submission...
        pass

    def submit_event(self, event=None):
        # Logic for manual event submission...
        pass
        
    def on_close(self):
        if self.stop_event.is_set(): return
        print("Shutdown sequence initiated...")
        self.stop_event.set()
        
        self.save_data_automatically()

        if self.ser and self.ser.is_open: self.ser.close(); print("Serial connection closed.")
        if self.psu:
            try: self.psu.write('OUTP OFF'); self.psu.close(); print("Power supply connection closed.")
            except Exception: pass

        self.root.quit()
        self.root.destroy()
        print("Script finished.")
        
    def save_data_automatically(self):
        """Saves data automatically without a GUI prompt."""
        if not self.all_data:
            print("No data to save.")
            return

        try: script_dir = os.path.dirname(os.path.abspath(sys.argv[0]))
        except: script_dir = os.getcwd()
            
        filename = f"sweep_data_{time.strftime('%Y-%m-%d_%H-%M-%S')}.csv"
        filepath = os.path.join(script_dir, filename)
        
        print(f"Automatically saving data to {filepath}...")
        
        log = sorted([{'t': t, 'w': w, 'e': ''} for t, w in self.all_data] + 
                     [{'t': t, 'w': '', 'e': e} for t, e in self.event_tags], 
                     key=lambda x: x['t'])
        try:
            with open(filepath, 'w', newline='') as f:
                writer = csv.writer(f)
                writer.writerow(['Time (s)', 'Weight (g)', 'Event'])
                for entry in log: writer.writerow([entry['t'], entry['w'], entry['e']])
            print("Data saved successfully.")
        except IOError as e:
            print(f"Error saving data: {e}")

if __name__ == '__main__':
    root = tk.Tk()
    app = App(root)
    root.mainloop()