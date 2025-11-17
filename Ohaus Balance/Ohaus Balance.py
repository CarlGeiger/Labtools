# -*- coding: utf-8 -*-
"""
Created on Thu Sep  4 13:52:16 2025

@author: cgeiger
"""

import serial
import time
import re
import sys
import os
import csv
from collections import deque
import matplotlib.pyplot as plt
import matplotlib.animation as animation
import tkinter as tk
from tkinter import filedialog, messagebox

# --- Configuration ---
MAX_DATA_POINTS = 100
# Update 10 times per second - a good balance of "live" and stable
UPDATE_INTERVAL_MS = 100

def clean_response(response_bytes):
    """
    Decodes and cleans the response from the balance to extract the weight.
    """
    try:
        response_str = response_bytes.decode('ascii', errors='ignore')
        # This regex is specifically designed to find the floating point number
        # that represents the weight.
        weight_match = re.search(r'([-\s]\s*\d+\.\d+)', response_str)

        if weight_match:
            # Cleans up spaces and converts to a float
            return float(weight_match.group(1).replace(" ", ""))
        return None
    except (ValueError, IndexError):
        return None

def animate(i, ser, xs, ys, start_time, last_weight, all_data):
    """
    This function is called periodically by FuncAnimation to update the plot.
    """
    try:
        if not ser.is_open:
            return

        # Aggressively clear buffers to prevent reading stale data.
        ser.reset_input_buffer()
        ser.reset_output_buffer()

        command = b'IP\r\n'
        ser.write(command)
        time.sleep(0.05) # Brief pause for the balance to respond

        # Read all available lines to find the most recent weight
        while ser.in_waiting > 0:
            response = ser.readline()
            if response and b'g' in response and b'Weight' not in response:
                weight = clean_response(response)
                if weight is not None:
                    # If the new reading is zero, but the last one wasn't,
                    # it's a communications flicker. Ignore it to prevent the plot from dipping.
                    if weight == 0.0 and last_weight[0] > 0.0001:
                        # Spurious zero reading, do nothing.
                        pass
                    else:
                        # This is a valid reading (or a return to a real zero), so update.
                        last_weight[0] = weight

        # Always append the last known good weight to the plot data.
        elapsed_time = time.time() - start_time
        current_weight = last_weight[0]

        xs.append(elapsed_time)
        ys.append(current_weight)
        all_data.append((elapsed_time, current_weight))

        # Redraw the plot every frame to keep the time axis moving smoothly
        ax.clear()
        ax.plot(list(xs), list(ys))

        plt.title('Ohaus Balance Live Reading')
        plt.ylabel('Weight (g)')
        plt.xlabel('Time (seconds)')

    except serial.SerialException as e:
        print(f"Serial Error during animation: {e}")
    except Exception as e:
        print(f"An error occurred during animation: {e}")

def on_close(event, ser, ani, all_data):
    """
    Event handler for when the plot window is closed. Handles data saving with a GUI.
    """
    print("Plot window closed.")
    # Stop the animation so it doesn't try to access the closed serial port.
    if ani.event_source is not None:
        ani.event_source.stop()
    
    # Close the serial port before doing anything else that might block.
    if ser and ser.is_open:
        ser.close()
        print("Serial connection closed.")

    # --- CSV EXPORT LOGIC WITH TKINTER GUI ---
    root = None # Initialize root to None
    if all_data:
        # Create a hidden root window for the dialogs
        root = tk.Tk()
        # Bring the dialogs to the front so they are not hidden
        root.attributes("-topmost", True)
        root.withdraw()

        save_choice = messagebox.askyesno("Save Data", "Would you like to save the collected data to a CSV?")
        
        if save_choice:
            # Default the save dialog to the script's directory
            script_dir = os.path.dirname(os.path.abspath(sys.argv[0]))
            default_filename = f"balance_data_{time.strftime('%Y-%m-%d_%H-%M-%S')}.csv"
            
            filename = filedialog.asksaveasfilename(
                initialdir=script_dir,
                initialfile=default_filename,
                defaultextension=".csv",
                filetypes=[("CSV files", "*.csv"), ("All files", "*.*")]
            )

            if filename: # If the user didn't cancel the dialog
                try:
                    with open(filename, 'w', newline='') as f:
                        writer = csv.writer(f)
                        writer.writerow(['Time (s)', 'Weight (g)'])
                        writer.writerows(all_data)
                    print(f"Data successfully saved to '{filename}'.")
                    messagebox.showinfo("Success", f"Data successfully saved to '{filename}'.")
                except IOError as e:
                    print(f"Error: Could not save file. {e}")
                    messagebox.showerror("Error", f"Could not save file:\n{e}")
            else:
                print("Save operation cancelled.")
        else:
            print("Data not saved.")

    # Explicitly destroy the tkinter root window to prevent hanging.
    if root:
        root.destroy()

    # Forcefully exit the script to ensure termination in all environments.
    sys.exit(0)

if __name__ == '__main__':
    balance_port = 'COM7'
    baudrate = 9600
    ser = None

    try:
        # A short timeout prevents the script from locking up
        ser = serial.Serial(balance_port, baudrate, timeout=0.1)
        print(f"Successfully connected to {balance_port}. Starting live plot...")
    except serial.SerialException as e:
        print(f"Error: Could not open port '{balance_port}'.")
        print(f"(System error: {e})")
        # Use sys.exit() for a clean exit, preventing the NameError.
        sys.exit(1)

    start_time = time.time()

    # Deque for efficient plotting of a subset of data
    xs = deque(maxlen=MAX_DATA_POINTS)
    ys = deque(maxlen=MAX_DATA_POINTS)
    
    # List to store all data for CSV export
    all_data = []
    
    # Use a mutable list to store the last valid weight so it can be
    # modified by the animate function.
    last_weight = [0.0]

    fig = plt.figure()
    ax = fig.add_subplot(1, 1, 1)

    # Bring the plot window to the front on startup
    try:
        # This more robust method works for TkAgg and other backends
        fig.canvas.manager.window.attributes('-topmost', 1)
        # Immediately turn it off so other windows can be on top later.
        fig.canvas.manager.window.attributes('-topmost', 0)
    except Exception:
        # This will fail on some backends, but is safe to ignore.
        print("Could not bring plot to front automatically (backend may not support it).")
        # Fallback to the previous method
        plt.get_current_fig_manager().show()

    print("Close the plot window to stop the script.")

    # Pass all data containers to the animation function
    ani = animation.FuncAnimation(fig, animate, fargs=(ser, xs, ys, start_time, last_weight, all_data), interval=UPDATE_INTERVAL_MS, cache_frame_data=False)

    # Connect the close event handler, passing all necessary objects
    fig.canvas.mpl_connect('close_event', lambda event: on_close(event, ser, ani, all_data))

    # This call will block until the last plot window is closed.
    plt.show(block=True)

    print("Script finished.")
    sys.exit(0)

