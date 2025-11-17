# -*- coding: utf-8 -*-
"""
Created on Thu Oct  2 10:44:12 2025

@author: cgeiger
"""

# -*- coding: utf-8 -*-
"""
Created on Thu Oct  2 10:44:12 2025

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

# --- Configuration ---
MAX_DATA_POINTS = 2000
PLOT_UPDATE_INTERVAL_MS = 100
POWER_SUPPLY_VISA_ADDRESS = 'USB0::0x0957::0xA807::US24M09702::INSTR'

# --- Worker Threads ---
def clean_response(response_bytes):
    try:
        response_str = response_bytes.decode('ascii', errors='ignore')
        weight_match = re.search(r'([-\s]\s*\d+\.\d+)', response_str)
        if weight_match: return float(weight_match.group(1).replace(" ", ""))
        return None
    except (ValueError, IndexError): return None

def data_acquisition_worker(ser, data_queue, stop_event, start_time):
    """
    This thread acquires data from the balance and robustly handles
    communication errors and erroneous zero readings.
    """
    print("Data acquisition thread started.")
    last_good_weight = None

    while not stop_event.is_set():
        current_weight_to_plot = None
        try:
            if not ser.is_open:
                break
            
            ser.reset_input_buffer()
            ser.write(b'IP\r\n')
            response = ser.readline()
            weight = clean_response(response)

            # --- NEW ROBUST LOGIC ---
            if weight is not None:
                # This is a valid number from the balance.
                if last_good_weight is None:
                    # This is the VERY FIRST valid reading. Accept it, even if it's zero.
                    # This "primes the pump" and allows the plot to start.
                    last_good_weight = weight
                    current_weight_to_plot = weight
                elif abs(weight) > 1e-9:
                    # This is a subsequent, valid, NON-ZERO reading. This is good data.
                    last_good_weight = weight
                    current_weight_to_plot = weight
                else:
                    # This is a subsequent, valid, but ZERO reading. Treat it as a glitch.
                    # Use the last known good non-zero value.
                    current_weight_to_plot = last_good_weight
            else:
                # This is a bad reading (empty or corrupted).
                # Use the last good weight if we have one, otherwise plot 0 until we do.
                current_weight_to_plot = last_good_weight if last_good_weight is not None else 0.0

            elapsed_time = time.perf_counter() - start_time
            data_queue.put((elapsed_time, current_weight_to_plot))

        except serial.SerialException:
            print("Serial error in acquisition thread. Stopping.")
            break
        except Exception as e:
            print(f"Error in acquisition thread: {e}")
            time.sleep(0.1)
    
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

# --- Main Application Class ---
class App:
    def __init__(self, root):
        self.root = root
        self.root.title("Live Data Plotter")
        self.root.minsize(800, 600)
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
            print("Successfully connected to balance on COM7.")
        except serial.SerialException as e:
            messagebox.showerror("Connection Error", f"Could not open port 'COM7'.\n{e}"); self.root.destroy(); sys.exit(1)
        try:
            rm = pyvisa.ResourceManager()
            self.psu = rm.open_resource(POWER_SUPPLY_VISA_ADDRESS)
            self.psu.timeout = 2000; self.psu.write('*RST'); self.psu.write('CURR 100e-3')
            print(f"Successfully connected to Power Supply: {self.psu.query('*IDN?').strip()}")
        except Exception as e:
            print(f"\nWarning: Could not connect to power supply. {e}\n"); self.psu = None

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

    def _start_threads(self):
        self.acq_thread = threading.Thread(target=data_acquisition_worker, args=(self.ser, self.data_queue, self.stop_event, self.start_time), daemon=True)
        self.acq_thread.start()
        if self.psu:
            self.psu_thread = threading.Thread(target=psu_control_worker, args=(self.psu, self.psu_command_queue, self.stop_event, self.event_queue, self.start_time), daemon=True)
            self.psu_thread.start()

    def animate(self):
        while not self.data_queue.empty():
            try:
                t, w = self.data_queue.get_nowait()
                self.xs.append(t); self.ys.append(w); self.all_data.append((t, w))
            except queue.Empty: break
        while not self.event_queue.empty():
            try: self.event_tags.append(self.event_queue.get_nowait())
            except queue.Empty: break
        
        if not self.ys:
            self.root.after(PLOT_UPDATE_INTERVAL_MS, self.animate)
            return

        self.ax.clear(); self.ax.plot(list(self.xs), list(self.ys))
        self.ax.set_title('Ohaus Balance Live Reading & PSU Control'); self.ax.set_ylabel('Weight (g)'); self.ax.set_xlabel('Time (seconds)')
        formatter = ScalarFormatter(useOffset=False); formatter.set_scientific(False)
        self.ax.yaxis.set_major_formatter(formatter)
        if self.event_tags:
            y_min, y_max = self.ax.get_ylim(); self.ax.margins(y=0.15)
            for t, text in self.event_tags:
                if self.xs and self.xs[0] <= t <= self.xs[-1]:
                    self.ax.axvline(x=t, color='k', linestyle='--', linewidth=1)
                    self.ax.text(t, y_max, text, rotation=0, va='top', ha='center', bbox=dict(boxstyle='round', facecolor='gold', alpha=0.7))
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
        print("Shutdown sequence initiated...")
        self.stop_event.set()
        
        if self.ser and self.ser.is_open: self.ser.close(); print("Serial connection closed.")
        if self.psu:
            try: self.psu.write('OUTP OFF'); self.psu.close(); print("Power supply connection closed.")
            except Exception: pass

        self.save_data_with_gui()
        self.root.quit()
        self.root.destroy()
        print("Script finished.")
        
    def save_data_with_gui(self):
        if not self.all_data:
            print("No data to save."); return
        save_choice = messagebox.askyesno("Save Data", "Would you like to save the collected data?")
        if save_choice:
            try: script_dir = os.path.dirname(os.path.abspath(sys.argv[0]))
            except: script_dir = os.getcwd()
            default_filename = f"balance_data_{time.strftime('%Y-%m-%d_%H-%M-%S')}.csv"
            filename = filedialog.asksaveasfilename(
                parent=self.root, initialdir=script_dir, initialfile=default_filename,
                defaultextension=".csv", filetypes=[("CSV files", "*.csv"), ("All files", "*.*")])
            if filename:
                log = sorted([{'t': t, 'w': w, 'e': ''} for t, w in self.all_data] + 
                             [{'t': t, 'w': '', 'e': e} for t, e in self.event_tags], 
                             key=lambda x: x['t'])
                try:
                    with open(filename, 'w', newline='') as f:
                        writer = csv.writer(f)
                        writer.writerow(['Time (s)', 'Weight (g)', 'Event'])
                        for entry in log: writer.writerow([entry['t'], entry['w'], entry['e']])
                    print(f"Data successfully saved to '{filename}'.")
                except IOError as e: messagebox.showerror("Error", f"Could not save file:\n{e}")

if __name__ == '__main__':
    root = tk.Tk()
    app = App(root)
    root.mainloop()