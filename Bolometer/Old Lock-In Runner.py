# -*- coding: utf-8 -*-
"""
Created on Mon Aug 25 12:04:39 2025

@author: cgeiger
"""

import time
import pyvisa
import matplotlib
# Force matplotlib to use the Qt5Agg backend, which is more stable for live plots in IDEs.
matplotlib.use('Qt5Agg')
import matplotlib.pyplot as plt
from matplotlib.widgets import TextBox
import matplotlib.animation as animation
from collections import deque
import datetime as dt
import threading
import queue
import csv
import numpy as np
import os
import tkinter as tk
from tkinter import simpledialog, messagebox

# --- 1. Configuration ---
# VISA Resource Name for the USB connection.
VISA_ADDRESS = 'USB0::0xB506::0x2000::005295::INSTR'

# Plotting configuration
MAX_DATA_POINTS = 5000
UPDATE_INTERVAL_S = 0.5 # Update interval in seconds

# --- 2. Data Storage & Synchronization ---
time_data = deque(maxlen=MAX_DATA_POINTS)
power_data = deque(maxlen=MAX_DATA_POINTS)
theta_phase_data = deque(maxlen=MAX_DATA_POINTS)
frequency_data = deque(maxlen=MAX_DATA_POINTS)
# Queues for thread-safe communication
data_queue = queue.Queue()
event_queue = queue.Queue()


# --- 3. Instrument Parameter Models ---
def get_responsivity(frequency_hz):
    """
    Calculates sensor responsivity (V/W) based on the most refined model,
    incorporating breakpoints from the datasheet.
    """
    if frequency_hz <= 0: return 1.0  # Avoid division by zero
    
    fe = 0.08  # Electrical breakpoint
    ft = 0.25  # Thermal breakpoint

    if frequency_hz <= fe:
        # Low-frequency rise (proportional to frequency)
        # Calibrated to hit 10,000 V/W at fe=0.08 Hz
        return 125000 * frequency_hz
    elif fe < frequency_hz <= ft:
        # Flat peak region between the breakpoints
        return 10000.0
    else: # frequency_hz > ft
        # High-frequency fall-off (inversely proportional to frequency)
        # Calibrated to hit the datasheet value of 2100 V/W at 1 Hz
        return 2100.0 / frequency_hz

TIME_CONSTANT_MAP = {
    0: (1e-6, "1 µs"), 1: (3e-6, "3 µs"), 2: (10e-6, "10 µs"), 3: (30e-6, "30 µs"),
    4: (100e-6, "100 µs"), 5: (300e-6, "300 µs"), 6: (1e-3, "1 ms"), 7: (3e-3, "3 ms"),
    8: (10e-3, "10 ms"), 9: (30e-3, "30 ms"), 10: (100e-3, "100 ms"), 11: (300e-3, "300 ms"),
    12: (1.0, "1 s"), 13: (3.0, "3 s"), 14: (10.0, "10 s"), 15: (30.0, "30 s"),
    16: (100.0, "100 s"), 17: (300.0, "300 s"), 18: (1000.0, "1 ks"), 19: (3000.0, "3 ks"),
    20: (10000.0, "10 ks"), 21: (30000.0, "30 ks")
}

# --- 4. Data Acquisition Thread ---
def data_acquisition_thread(instrument, stop_event, csv_writer, start_time, file_lock, initial_params, data_file):
    """
    This function runs in a separate thread, gets data, saves it to CSV, and puts it in a queue.
    """
    last_freq = initial_params['freq']
    last_tc_index = initial_params['tc_index']
    
    potential_new_freq = -1.0
    freq_stable_counter = 0
    potential_new_tc = -1
    tc_stable_counter = 0
    stability_threshold = 3 # Needs 3 consecutive readings to be considered stable

    while not stop_event.is_set():
        try:
            # Query all parameters first
            freq_str = instrument.query('FREQ?')
            tc_index_str = instrument.query('OFLT?')
            detected_freq = float(freq_str)
            detected_tc_index = int(tc_index_str)
            
            # Frequency Change Detection Logic
            if abs(detected_freq - last_freq) > 0.01:
                if abs(detected_freq - potential_new_freq) < 0.01:
                    freq_stable_counter += 1
                else:
                    potential_new_freq = detected_freq
                    freq_stable_counter = 1
                
                if freq_stable_counter >= stability_threshold:
                    event_name = f"Freq -> {potential_new_freq:.2f} Hz"
                    current_time_event = dt.datetime.now()
                    elapsed_seconds_event = (current_time_event - start_time).total_seconds()
                    event_queue.put((elapsed_seconds_event, event_name))
                    timestamp_event = current_time_event.strftime('%Y-%m-%d %H:%M:%S.%f')[:-3]
                    with file_lock:
                        csv_writer.writerow([timestamp_event, '', '', '', '', '', '', '', event_name])
                        data_file.flush()
                    last_freq = potential_new_freq
                    potential_new_freq, freq_stable_counter = -1.0, 0
            else:
                potential_new_freq, freq_stable_counter = -1.0, 0

            # Time Constant Change Detection Logic
            if detected_tc_index != last_tc_index:
                if detected_tc_index == potential_new_tc:
                    tc_stable_counter += 1
                else:
                    potential_new_tc = detected_tc_index
                    tc_stable_counter = 1
                
                if tc_stable_counter >= stability_threshold:
                    tc_val, tc_str = TIME_CONSTANT_MAP.get(potential_new_tc, (0, "Unknown"))
                    event_name = f"TC -> {tc_str}"
                    current_time_event = dt.datetime.now()
                    elapsed_seconds_event = (current_time_event - start_time).total_seconds()
                    event_queue.put((elapsed_seconds_event, event_name))
                    timestamp_event = current_time_event.strftime('%Y-%m-%d %H:%M:%S.%f')[:-3]
                    with file_lock:
                        csv_writer.writerow([timestamp_event, '', '', '', '', '', '', '', event_name])
                        data_file.flush()
                    last_tc_index = potential_new_tc
                    potential_new_tc, tc_stable_counter = -1, 0
            else:
                potential_new_tc, tc_stable_counter = -1, 0

            # Get signal data
            r_str = instrument.query('OUTP? 2')
            theta_str = instrument.query('OUTP? 3')
            
            r_val = float(r_str)
            theta_val = float(theta_str)
            current_time = dt.datetime.now()
            
            responsivity = get_responsivity(detected_freq)
            power_watts = r_val / responsivity if responsivity > 0 else 0
            time_constant_val, _ = TIME_CONSTANT_MAP.get(detected_tc_index, (0, "Unknown"))
            elapsed_seconds = (current_time - start_time).total_seconds()
            
            timestamp = current_time.strftime('%Y-%m-%d %H:%M:%S.%f')[:-3]
            
            with file_lock:
                csv_writer.writerow([timestamp, '', '', r_val, theta_val, power_watts, detected_freq, time_constant_val, ''])

            data_queue.put((elapsed_seconds, r_val, theta_val, power_watts, detected_freq))
            
            time.sleep(UPDATE_INTERVAL_S)
        except pyvisa.errors.VisaIOError:
            print("VISA Error in data thread. Stopping acquisition.")
            break
        except Exception as e:
            if not stop_event.is_set():
                print(f"An unexpected error occurred in data thread: {e}")
                time.sleep(2)

# --- 5. Plotting Setup ---
fig, ax = plt.subplots(figsize=(12, 7))
plt.subplots_adjust(bottom=0.2)

line_power, = ax.plot([], [], 'g-', label='Power')
ax_phase = ax.twinx()
line_phase, = ax_phase.plot([], [], 'm-', label='Θ (Phase)')
live_text = ax.text(0.98, 0.98, '', transform=ax.transAxes, fontsize=12,
                    verticalalignment='top', horizontalalignment='right',
                    bbox=dict(boxstyle='round,pad=0.5', fc='wheat', alpha=0.5))

def setup_plots():
    """Configures the plot's appearance."""
    fig.suptitle('Live Data from SR865A (USB)', fontsize=16)
    ax.set_xlabel('Elapsed Time (s)')
    ax.set_ylabel('Power (W)', color='g')
    ax.tick_params(axis='y', labelcolor='g')
    ax.grid(True)
    ax_phase.set_ylabel('Phase (°)', color='m')
    ax_phase.tick_params(axis='y', labelcolor='m')
    lines, labels = ax.get_legend_handles_labels()
    lines_phase, labels_phase = ax_phase.get_legend_handles_labels()
    ax.legend(lines + lines_phase, labels + labels_phase, loc='upper left')
    fig.tight_layout(rect=[0, 0.1, 1, 0.95])

# --- 6. Animation Function ---
def get_si_scaling(data, base_unit):
    """Determines the best SI unit and scaling factor for a set of data."""
    if not data: return base_unit, 1.0
    max_val = np.max(np.abs(data))
    if max_val >= 1.0: return base_unit, 1.0
    elif max_val >= 1e-3: return 'm' + base_unit, 1e3
    elif max_val >= 1e-6: return 'µ' + base_unit, 1e6
    else: return 'n' + base_unit, 1e9

event_text_high = True

def animate(i):
    """
    This function gets data and events from the queues and updates the plot.
    """
    global event_text_high
    while not data_queue.empty():
        try:
            elapsed_time, r_val, theta_val, power_val, detected_freq = data_queue.get_nowait()
            time_data.append(elapsed_time)
            theta_phase_data.append(theta_val)
            power_data.append(power_val)
            frequency_data.append(detected_freq)
        except queue.Empty: break
            
    while not event_queue.empty():
        try:
            elapsed_time, event_name = event_queue.get_nowait()
            ax.axvline(x=elapsed_time, color='k', linestyle='--', linewidth=1)
            
            if event_text_high:
                y_pos = ax.get_ylim()[1] * 0.95
                va = 'top'
            else:
                y_pos = ax.get_ylim()[0]
                va = 'bottom'
            
            ax.text(elapsed_time, y_pos, event_name, rotation=90, 
                     verticalalignment=va, horizontalalignment='right', fontsize=9)
            
            event_text_high = not event_text_high # Flip for the next event
        except queue.Empty: break
            
    if time_data:
        unit_p, factor_p = get_si_scaling(power_data, 'W')
        scaled_p = [v * factor_p for v in power_data]
        line_power.set_data(time_data, scaled_p)
        ax.set_ylabel(f'Power ({unit_p})', color='g')

        line_phase.set_data(time_data, theta_phase_data)

        ax.relim(), ax.autoscale_view()
        ax_phase.relim(), ax_phase.autoscale_view()
        
        last_time = time_data[-1]
        last_power = power_data[-1]
        unit_p_live, factor_p_live = get_si_scaling([last_power], 'W')
        live_text.set_text(f'Time: {last_time:.2f} s\nPower: {last_power*factor_p_live:.4f} {unit_p_live}')
        
        fig.canvas.draw(), fig.canvas.flush_events()

# --- 7. Main Program ---
def main():
    instrument, data_thread = None, None
    data_file = None
    stop_event = threading.Event()
    file_lock = threading.Lock()
    temp_filename = "temp_lockin_data.csv"
    
    try:
        print(f"Saving data temporarily to: {temp_filename}")
        data_file = open(temp_filename, 'w', newline='')
        data_csv_writer = csv.writer(data_file)
        data_csv_writer.writerow(['Timestamp', 'X (V)', 'Y (V)', 'R (V)', 'Phase (deg)', 'Power (W)', 'Frequency (Hz)', 'Time Constant (s)', 'Events'])

        print("Initializing VISA Resource Manager...")
        rm = pyvisa.ResourceManager()
        instrument = rm.open_resource(VISA_ADDRESS)
        instrument.timeout = 10000
        instrument.read_termination, instrument.write_termination = '\n', '\n'
        instrument.clear()
        
        identity = instrument.query('*IDN?')
        print(f"Successfully connected to: {identity.strip()}")
        
        # Detect initial parameters
        initial_freq = float(instrument.query('FREQ?'))
        initial_tc_index = int(instrument.query('OFLT?'))
        _, initial_tc_str = TIME_CONSTANT_MAP.get(initial_tc_index, (0, "Unknown"))
        
        print(f"Initial Frequency: {initial_freq:.2f} Hz")
        print(f"Initial Time Constant: {initial_tc_str}")

        start_time = dt.datetime.now()
        event_name = f"Start @ {initial_freq:.2f} Hz, TC: {initial_tc_str}"
        event_queue.put((0, event_name))
        timestamp = start_time.strftime('%Y-%m-%d %H:%M:%S.%f')[:-3]
        with file_lock:
            data_csv_writer.writerow([timestamp, '', '', '', '', '', '', '', event_name])
            data_file.flush()

        print("Starting data acquisition...")
        initial_params = {'freq': initial_freq, 'tc_index': initial_tc_index}
        data_thread = threading.Thread(target=data_acquisition_thread, args=(instrument, stop_event, data_csv_writer, start_time, file_lock, initial_params, data_file))
        data_thread.daemon = True
        data_thread.start()

        setup_plots()

        def submit_event(text):
            event_name = text
            if event_name:
                current_time = dt.datetime.now()
                elapsed_seconds = (current_time - start_time).total_seconds()
                event_queue.put((elapsed_seconds, event_name))
                
                timestamp = current_time.strftime('%Y-%m-%d %H:%M:%S.%f')[:-3]
                with file_lock:
                    data_csv_writer.writerow([timestamp, '', '', '', '', '', '', '', event_name])
                    data_file.flush()
            text_box.set_val("")

        ax_box = plt.axes([0.15, 0.05, 0.7, 0.075])
        text_box = TextBox(ax_box, 'Log Event:', initial="")
        text_box.on_submit(submit_event)

        ani = animation.FuncAnimation(fig, animate, interval=200, blit=False, cache_frame_data=False)
        plt.ion(), plt.show()

        print("\nPlotting is live. Close the plot window to exit.")
        while plt.fignum_exists(fig.number):
            plt.pause(0.1)

    except Exception as e:
        print(f"\nAn unexpected error occurred during setup: {e}")

    finally:
        print("\nShutting down...")
        stop_event.set()
        if data_thread: data_thread.join(timeout=2)
        if instrument: instrument.close(); print("Instrument connection closed.")
        if data_file: data_file.close(); print("Temporary data file closed.")

    if os.path.exists(temp_filename):
        try:
            root = tk.Tk()
            root.withdraw()
            save_choice = messagebox.askyesno("Save Data", "Do you want to save the collected data?")
            if save_choice:
                user_filename = simpledialog.askstring("Save Data", "Enter filename to save data:", parent=root)
                if user_filename:
                    if not user_filename.lower().endswith('.csv'): final_filename = user_filename + '.csv'
                    else: final_filename = user_filename
                else:
                    timestamp_str = dt.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
                    final_filename = f"data_{timestamp_str}.csv"
                os.rename(temp_filename, final_filename)
                print(f"Data saved to: {final_filename}")
            else:
                os.remove(temp_filename)
                print("Temporary data file discarded.")
            root.destroy()
        except (OSError, tk.TclError) as e:
            print(f"Error during file save/delete: {e}")
            print(f"Data is still available in '{temp_filename}'")
    
    print("Script finished.")


if __name__ == "__main__":
    main()
