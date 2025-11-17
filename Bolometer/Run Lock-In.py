# -*- coding: utf-8 -*-
"""
Created on Thu Aug 28 15:33:31 2025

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
r_magnitude_data = deque(maxlen=MAX_DATA_POINTS)
power_data = deque(maxlen=MAX_DATA_POINTS)
theta_phase_data = deque(maxlen=MAX_DATA_POINTS)
frequency_data = deque(maxlen=MAX_DATA_POINTS)
# Queues for thread-safe communication
data_queue = queue.Queue()
event_queue = queue.Queue()


# --- 3. Instrument Parameter Models ---
def get_responsivity(frequency_hz):
    """
    Calculates sensor responsivity (V/W) based on an empirical calibration.
    This model is derived from analyzing "Calibration.csv" at two known
    power levels (3.959 µW and 7.610 µW). It uses log-log interpolation.
    """
    # --- NEW: Dual-Power Empirically Calibrated Data Points ---
    # (Frequency in Hz, Calibrated Responsivity in V/W)
    cal_freqs = np.array([
        1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0
    ])
    cal_resps = np.array([
        2486, 3164, 3453, 3501, 3516,
        3494, 3464, 3408, 3346, 3269
    ])

    if frequency_hz <= 0: return 1.0

    # Interpolate in log-log space for accuracy with this type of data
    log_freq = np.log10(frequency_hz)
    log_cal_freqs = np.log10(cal_freqs)
    log_cal_resps = np.log10(cal_resps)
    
    # np.interp handles extrapolation by returning the edge values, which is safe.
    interpolated_log_resp = np.interp(log_freq, log_cal_freqs, log_cal_resps)
    
    # Convert back from log scale
    return 10**interpolated_log_resp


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
    
    potential_new_freq, freq_stable_counter = -1.0, 0
    potential_new_tc, tc_stable_counter = -1, 0
    stability_threshold = 3

    while not stop_event.is_set():
        try:
            # Query all parameters
            freq_str = instrument.query('FREQ?')
            tc_index_str = instrument.query('OFLT?')
            detected_freq, detected_tc_index = float(freq_str), int(tc_index_str)
            
            # Frequency Change Detection
            if abs(detected_freq - last_freq) > 0.01:
                if abs(detected_freq - potential_new_freq) < 0.01: freq_stable_counter += 1
                else: potential_new_freq, freq_stable_counter = detected_freq, 1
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
            else: potential_new_freq, freq_stable_counter = -1.0, 0

            # Time Constant Change Detection
            if detected_tc_index != last_tc_index:
                if detected_tc_index == potential_new_tc: tc_stable_counter += 1
                else: potential_new_tc, tc_stable_counter = detected_tc_index, 1
                if tc_stable_counter >= stability_threshold:
                    _, tc_str = TIME_CONSTANT_MAP.get(potential_new_tc, (0, "Unknown"))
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
            else: potential_new_tc, tc_stable_counter = -1, 0

            # Get signal data
            r_str, theta_str = instrument.query('OUTP? 2'), instrument.query('OUTP? 3')
            r_val, theta_val = float(r_str), float(theta_str)
            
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
        except pyvisa.errors.VisaIOError: break
        except Exception as e:
            if not stop_event.is_set(): print(f"Error in data thread: {e}")

# --- 5. Plotting Setup ---
fig, (ax1, ax2) = plt.subplots(2, 1, sharex=True, figsize=(12, 8))
plt.subplots_adjust(bottom=0.2, hspace=0.3)

# Top plot for R and Phase
line_magnitude, = ax1.plot([], [], 'g-', label='Magnitude')
ax1_phase = ax1.twinx()
line_phase, = ax1_phase.plot([], [], 'm-', label='Θ (Phase)')

# Bottom plot for Power
line_power, = ax2.plot([], [], 'b-', label='Power')

# Live text box is now anchored to the figure
live_text = fig.text(0.99, 0.98, '', transform=fig.transFigure, fontsize=12,
                     verticalalignment='top', horizontalalignment='right',
                     bbox=dict(boxstyle='round,pad=0.5', fc='wheat', alpha=0.5))

def setup_plots():
    """Configures the plot's appearance."""
    fig.suptitle('Live Data from SR865A (USB)', fontsize=16)
    
    # Configure top plot (R and Phase)
    ax1.set_ylabel('Magnitude (V)', color='g')
    ax1.tick_params(axis='y', labelcolor='g')
    ax1.grid(True)
    ax1_phase.set_ylabel('Phase (°)', color='m')
    ax1_phase.tick_params(axis='y', labelcolor='m')
    lines1, labels1 = ax1.get_legend_handles_labels()
    lines1p, labels1p = ax1_phase.get_legend_handles_labels()
    ax1.legend(lines1 + lines1p, labels1 + labels1p, loc='upper left')

    # Configure bottom plot (Power)
    ax2.set_xlabel('Elapsed Time (s)')
    ax2.set_ylabel('Power (W)', color='b')
    ax2.tick_params(axis='y', labelcolor='b')
    ax2.grid(True)
    ax2.legend(loc='upper left')
    
    # Adjust top margin to make space for event labels
    fig.tight_layout(rect=[0, 0.1, 1, 0.92])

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
            r_magnitude_data.append(r_val)
            theta_phase_data.append(theta_val)
            power_data.append(power_val)
            frequency_data.append(detected_freq)
        except queue.Empty: break
            
    while not event_queue.empty():
        try:
            elapsed_time, event_name = event_queue.get_nowait()
            ax1.axvline(x=elapsed_time, color='k', linestyle='--', linewidth=1)
            ax2.axvline(x=elapsed_time, color='k', linestyle='--', linewidth=1)
            
            # Alternate horizontal text at the top
            y_pos = 1.12 if event_text_high else 1.02
            va = 'bottom'
            
            ax1.text(elapsed_time, y_pos, event_name, transform=ax1.get_xaxis_transform(), 
                     verticalalignment=va, horizontalalignment='center', fontsize=9,
                     bbox=dict(boxstyle='round,pad=0.2', fc='yellow', alpha=0.7))
            
            # --- FIX: Always flip the position for every event ---
            event_text_high = not event_text_high
        except queue.Empty: break
            
    if time_data:
        # Update top plot (Magnitude)
        unit_r, factor_r = get_si_scaling(r_magnitude_data, 'V')
        scaled_r = [v * factor_r for v in r_magnitude_data]
        line_magnitude.set_data(time_data, scaled_r)
        ax1.set_ylabel(f'Magnitude ({unit_r})', color='g')
        
        # Update top plot (Phase)
        line_phase.set_data(time_data, theta_phase_data)
        
        # Update bottom plot (Power)
        unit_p, factor_p = get_si_scaling(power_data, 'W')
        scaled_p = [v * factor_p for v in power_data]
        line_power.set_data(time_data, scaled_p)
        ax2.set_ylabel(f'Power ({unit_p})', color='b')

        # Autoscale all axes
        ax1.relim(), ax1.autoscale_view()
        ax1_phase.relim(), ax1_phase.autoscale_view()
        ax2.relim(), ax2.autoscale_view()
        
        # Update live text box
        last_time, last_r, last_power = time_data[-1], r_magnitude_data[-1], power_data[-1]
        unit_r_live, factor_r_live = get_si_scaling([last_r], 'V')
        unit_p_live, factor_p_live = get_si_scaling([last_power], 'W')
        live_text.set_text(f'Time: {last_time:.2f} s\nMag: {last_r*factor_r_live:.4f} {unit_r_live}\nPower: {last_power*factor_p_live:.4f} {unit_p_live}')
        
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

