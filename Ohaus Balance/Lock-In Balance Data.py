# -*- coding: utf-8 -*-
"""
Created on Fri Oct  3 08:21:45 2025

@author: cgeiger
"""

import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
from scipy.signal import butter, filtfilt
import tkinter as tk
from tkinter import filedialog

def generate_dynamic_reference(signal_time, event_times):
    """Generates sine and cosine reference signals based on event timestamps."""
    indices = np.searchsorted(event_times, signal_time, side='right') - 1
    indices = np.clip(indices, 0, len(event_times) - 2)
    t_start = event_times[indices]
    t_end = event_times[indices + 1]
    progress = (signal_time - t_start) / (t_end - t_start)
    phase = 2 * np.pi * progress
    return np.sin(phase), np.cos(phase)

def apply_low_pass_filter(data, cutoff_hz, sampling_rate, order=4):
    """Applies a low-pass Butterworth filter to the data."""
    nyquist = 0.5 * sampling_rate
    normal_cutoff = cutoff_hz / nyquist
    b, a = butter(order, normal_cutoff, btype='low', analog=False)
    filtered_data = filtfilt(b, a, data)
    return filtered_data

def main():
    """Main function to run the lock-in analysis."""
    root = tk.Tk()
    root.withdraw()

    print("\nPlease select your data file in the file explorer window...")
    filepath = filedialog.askopenfilename(
        title="Select your signal data file",
        filetypes=(("CSV files", "*.csv"), ("All files", "*.*"))
    )

    if not filepath:
        print("No file selected. Exiting.")
        return

    print(f"File selected: {filepath}")

    try:
        data_df = pd.read_csv(filepath)
        required_cols = {'Time (s)', 'Weight (g)', 'Event'}
        if not required_cols.issubset(data_df.columns):
            print(f"Error: CSV must contain the columns: {', '.join(required_cols)}")
            return
    except Exception as e:
        print(f"Error reading file: {e}")
        return

    print("\nCleaning and validating data...")
    data_df['Weight (g)'] = pd.to_numeric(data_df['Weight (g)'], errors='coerce')
    nan_count = data_df['Weight (g)'].isnull().sum()
    if nan_count > 0:
        print(f"Found and fixed {nan_count} missing/non-numeric value(s) in 'Weight (g)'.")
        data_df['Weight (g)'].fillna(method='ffill', inplace=True)
        data_df.dropna(subset=['Weight (g)'], inplace=True)

    signal_time = data_df['Time (s)'].values
    signal_value = data_df['Weight (g)'].values
    
    signal_value_ac = signal_value - np.mean(signal_value)
    print(f"Removed DC offset of {np.mean(signal_value):.4f} g from the signal.")
    
    pulse_on_events = data_df[data_df['Event'] == 'Pulse ON']
    if pulse_on_events.empty:
        print("\nError: No 'Pulse ON' events found in the 'Event' column.")
        return
    event_times = pulse_on_events['Time (s)'].values
    print(f"Found {len(event_times)} 'Pulse ON' events to use as reference.")

    ref_sin, ref_cos = generate_dynamic_reference(signal_time, event_times)
    x_channel = signal_value_ac * ref_sin
    y_channel = signal_value_ac * ref_cos

    time_diffs = np.diff(signal_time)
    sampling_rate = 1 / np.mean(time_diffs)
    cutoff_hz = 0.01
    
    x_filtered = apply_low_pass_filter(x_channel, cutoff_hz, sampling_rate)
    y_filtered = apply_low_pass_filter(y_channel, cutoff_hz, sampling_rate)

    magnitude = 2 * np.sqrt(x_filtered**2 + y_filtered**2)

    settling_time = int(2 * sampling_rate / cutoff_hz)
    if len(magnitude) > settling_time:
        stable_region = magnitude[settling_time:]
        stable_magnitude = np.mean(stable_region)
        stable_std_dev = np.std(stable_region)
        
        print("\n--- Results ---")
        print(f"Recovered Weight Amplitude: {stable_magnitude:.6f} g")
        print(f"Standard Deviation (Noise): ± {stable_std_dev:.6f} g")
    else:
        stable_magnitude = np.nan
        stable_std_dev = np.nan
        print("\n--- Results ---")
        print("Warning: Not enough data for a stable average after filter settling.")

    # --- Plotting (Revised 4-Plot Layout) ---
    fig, axs = plt.subplots(4, 1, figsize=(12, 10), sharex=True)
    fig.suptitle('Lock-in Analysis Full Diagnostics', fontsize=16)

    # Plot 1: Original Raw Signal
    axs[0].plot(signal_time, signal_value, label='Original Signal', alpha=0.7)
    axs[0].plot(event_times, pulse_on_events['Weight (g)'].values, 'ro', label='Pulse ON Events')
    axs[0].set_title('1. Original Signal and Detected Events')
    axs[0].set_ylabel('Weight (g)')
    axs[0].legend()
    axs[0].grid(True)

    # Plot 2: Unfiltered X and Y Components
    axs[1].plot(signal_time, x_channel, label='X Channel (Unfiltered)')
    axs[1].plot(signal_time, y_channel, label='Y Channel (Unfiltered)', alpha=0.7)
    axs[1].set_title('2. Mixed Channels (Before Filtering)')
    axs[1].set_ylabel('Mixed Amplitude')
    axs[1].legend()
    axs[1].grid(True)

    # Plot 3: Filtered X and Y Components
    axs[2].plot(signal_time, x_filtered, label='Filtered X')
    axs[2].plot(signal_time, y_filtered, label='Filtered Y')
    axs[2].set_title('3. Filtered Channels (Signal Components)')
    axs[2].set_ylabel('Filtered Amplitude')
    axs[2].legend()
    axs[2].grid(True)

    # Plot 4: Final Recovered Magnitude
    axs[3].plot(signal_time, magnitude, label='Recovered Magnitude (R)')
    if not np.isnan(stable_magnitude):
        result_text = f'Mean: {stable_magnitude:.4f} ± {stable_std_dev:.4f} g'
        axs[3].axhline(stable_magnitude, color='r', linestyle='--', label=result_text)
    axs[3].set_title('4. Final Recovered Magnitude')
    axs[3].set_xlabel('Time (s)')
    axs[3].set_ylabel('Weight (g)')
    axs[3].legend()
    axs[3].grid(True)
    
    plt.tight_layout(rect=[0, 0, 1, 0.96])
    plt.show()

if __name__ == '__main__':
    main()