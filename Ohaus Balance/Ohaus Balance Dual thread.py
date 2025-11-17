# -*- coding: utf-8 -*-
"""
Created on Tue Sep  9 14:35:19 2025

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
import matplotlib.pyplot as plt
import matplotlib.animation as animation
from matplotlib.widgets import TextBox
from matplotlib.ticker import ScalarFormatter
import tkinter as tk
from tkinter import filedialog, messagebox

# --- Configuration ---
MAX_DATA_POINTS = 2000
PLOT_UPDATE_INTERVAL_MS = 50


def clean_response(response_bytes):
    """
    Decodes and cleans the response from the balance to extract the weight.
    """
    try:
        response_str = response_bytes.decode('ascii', errors='ignore')
        weight_match = re.search(r'([-\s]\s*\d+\.\d+)', response_str)
        if weight_match:
            return float(weight_match.group(1).replace(" ", ""))
        return None
    except (ValueError, IndexError):
        return None

def data_acquisition_worker(ser, data_queue, stop_event, start_time):
    """
    This function runs in a separate thread and its only job is to
    acquire data from the balance as fast as possible.
    """
    print("Data acquisition thread started.")
    last_weight = 0.0
    zero_counter = 0
    ZERO_THRESHOLD = 3  # Require 3 consecutive zero readings to accept it

    while not stop_event.is_set():
        try:
            if not ser.is_open:
                break

            ser.reset_input_buffer()
            command = b'IP\r\n'
            ser.write(command)
            response = ser.readline()
            
            current_weight = last_weight # Default to last known weight

            if response and b'g' in response:
                weight = clean_response(response)
                if weight is not None:
                    # CORRECTED LOGIC: Check absolute value to allow for negative readings
                    if abs(weight) < 0.0001:
                        zero_counter += 1
                        if zero_counter >= ZERO_THRESHOLD:
                            current_weight = 0.0
                            last_weight = 0.0
                        else:
                            current_weight = last_weight  # Ignore transient zero
                    else:  # We got a valid, non-zero reading (positive or negative)
                        zero_counter = 0
                        current_weight = weight
                        last_weight = weight
                # If parsing fails (weight is None), current_weight remains last_weight
            # If no valid response, current_weight remains last_weight
            
            elapsed_time = time.perf_counter() - start_time
            data_queue.put((elapsed_time, current_weight))

        except serial.SerialException:
            break
        except Exception as e:
            print(f"Error in acquisition thread: {e}")
            time.sleep(0.1)
    
    print("Data acquisition thread finished.")

def animate(i, data_queue, xs, ys, all_data, event_queue, event_tags):
    """
    Updates the plot by reading from the data queue and drawing event tags.
    """
    # Process new data points
    while not data_queue.empty():
        try:
            elapsed_time, current_weight = data_queue.get_nowait()
            xs.append(elapsed_time)
            ys.append(current_weight)
            all_data.append((elapsed_time, current_weight))
        except queue.Empty:
            break
            
    # Process new event tags
    while not event_queue.empty():
        try:
            event_tags.append(event_queue.get_nowait())
        except queue.Empty:
            break
    
    ax.clear()
    ax.plot(list(xs), list(ys))
    
    formatter = ScalarFormatter(useOffset=False)
    formatter.set_scientific(False)
    ax.yaxis.set_major_formatter(formatter)

    if event_tags:
        ax.margins(y=0.15)
        y_min, y_max = ax.get_ylim()
        
        for event_time, event_text in event_tags:
            if xs and xs[0] <= event_time <= xs[-1]:
                ax.axvline(x=event_time, color='k', linestyle='--', linewidth=1)
                ax.text(event_time, y_max, event_text,
                        rotation=0,
                        verticalalignment='top',
                        horizontalalignment='center',
                        bbox=dict(boxstyle='round', facecolor='gold', alpha=0.7))

    ax.set_title('Ohaus Balance Live Reading')
    ax.set_ylabel('Weight (g)')
    ax.set_xlabel('Time (seconds)')

    if len(xs) == MAX_DATA_POINTS:
        ax.set_xlim(xs[0], xs[-1])


def on_close(event, ser, stop_event, acquisition_thread, all_data, event_tags):
    """
    Handles the entire shutdown sequence when the plot window is closed.
    """
    print("Plot window closed. Starting shutdown sequence...")
    
    if not stop_event.is_set():
        stop_event.set()
    if acquisition_thread.is_alive():
        acquisition_thread.join()

    if ser and ser.is_open:
        ser.close()
        print("Serial connection closed.")

    save_data_with_gui(all_data, event_tags)

    print("Script finished.")
    os._exit(0)

def save_data_with_gui(all_data, event_tags):
    """
    Handles the GUI logic for saving combined data and event tags to a single file.
    """
    if not all_data:
        print("No data to save.")
        return

    root = tk.Tk()
    root.attributes("-topmost", True)
    root.withdraw()
    save_choice = messagebox.askyesno("Save Data", "Would you like to save the collected data?")
    
    if save_choice:
        script_dir = os.path.dirname(os.path.abspath(sys.argv[0]))
        default_filename = f"balance_data_{time.strftime('%Y-%m-%d_%H-%M-%S')}.csv"
        filename = filedialog.asksaveasfilename(
            initialdir=script_dir,
            initialfile=default_filename,
            defaultextension=".csv",
            filetypes=[("CSV files", "*.csv"), ("All files", "*.*")]
        )
        if filename:
            combined_log = []
            for time_s, weight_g in all_data:
                combined_log.append({'time': time_s, 'weight': weight_g, 'event': ''})
            
            for time_s, event_text in event_tags:
                combined_log.append({'time': time_s, 'weight': '', 'event': event_text})

            combined_log.sort(key=lambda x: x['time'])

            try:
                with open(filename, 'w', newline='') as f:
                    writer = csv.writer(f)
                    writer.writerow(['Time (s)', 'Weight (g)', 'Event'])
                    for entry in combined_log:
                        writer.writerow([entry['time'], entry['weight'], entry['event']])
                print(f"Data and events successfully saved to '{filename}'.")
            except IOError as e:
                messagebox.showerror("Error", f"Could not save file:\n{e}")
        else:
            print("Save operation cancelled.")
    else:
        print("Data not saved.")
        
    root.destroy()

def submit_event(text, event_queue, start_time, text_box_widget):
    """
    Callback for the TextBox. Logs the entered text as an event.
    """
    if not text or not text.strip():
        text_box_widget.set_val("")
        return

    event_text = text.strip()

    # Log the event
    event_time = time.perf_counter() - start_time
    event_queue.put((event_time, event_text))
    print(f"Event '{event_text}' logged at {event_time:.2f}s.")
    text_box_widget.set_val("")

if __name__ == '__main__':
    balance_port = 'COM7'
    baudrate = 9600
    ser = None

    # --- Connect to Balance ---
    try:
        ser = serial.Serial(balance_port, baudrate, timeout=0.1)
        print(f"Successfully connected to {balance_port}.")
    except serial.SerialException as e:
        print(f"Error: Could not open port '{balance_port}'. {e}")
        sys.exit(1)

    start_time = time.perf_counter()
    
    data_queue = queue.Queue()
    event_queue = queue.Queue()
    stop_event = threading.Event()
    
    acquisition_thread = threading.Thread(
        target=data_acquisition_worker,
        args=(ser, data_queue, stop_event, start_time)
    )
    
    xs = deque(maxlen=MAX_DATA_POINTS)
    ys = deque(maxlen=MAX_DATA_POINTS)
    all_data = []
    event_tags = []

    fig = plt.figure()
    fig.subplots_adjust(bottom=0.2)
    ax = fig.add_subplot(1, 1, 1)

    fig.canvas.mpl_connect('close_event', 
        lambda event: on_close(event, ser, stop_event, acquisition_thread, all_data, event_tags))
    
    axbox = fig.add_axes([0.1, 0.05, 0.8, 0.075])
    text_box = TextBox(axbox, 'Event Tag:', initial="")
    text_box.on_submit(lambda text: submit_event(text, event_queue, start_time, text_box))

    acquisition_thread.start()

    ani = animation.FuncAnimation(
        fig, animate, fargs=(data_queue, xs, ys, all_data, event_queue, event_tags), 
        interval=PLOT_UPDATE_INTERVAL_MS, cache_frame_data=False
    )
    
    plt.show(block=True)

