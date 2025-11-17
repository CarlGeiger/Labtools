# -*- coding: utf-8 -*-
"""
Created on Thu Sep 25 13:07:00 2025

@author: cgeiger
"""

import pandas as pd
import matplotlib.pyplot as plt
from matplotlib.ticker import EngFormatter
import tkinter as tk
from tkinter import filedialog
import os
import mplcursors
import numpy as np
import datetime as dt

# --- Calibration Model ---
# Based on the final, validated calibration from your "Calibration3.csv" data.
def get_responsivity(frequency_hz):
    """
    Calculates sensor responsivity (V/W) based on the final empirical calibration.
    """
    cal_freqs = np.array([1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0])
    cal_resps = np.array([2486, 3164, 3453, 3501, 3516, 3494, 3464, 3408, 3346, 3269])
    if frequency_hz <= 0: return 1.0
    log_freq = np.log10(frequency_hz)
    log_cal_freqs = np.log10(cal_freqs)
    log_cal_resps = np.log10(cal_resps)
    interpolated_log_resp = np.interp(log_freq, log_cal_freqs, log_cal_resps)
    return 10**interpolated_log_resp

def definitive_time_parser(df):
    """
    A robust parser that detects the timestamp format (full or relative)
    and processes the entire file accordingly, preventing errors.
    """
    # Find the first valid timestamp string to detect the format
    first_ts_str = df['Timestamp'].dropna().iloc[0]

    # --- Case 1: Full Timestamps (e.g., YYYY-MM-DD HH:MM:SS.f) ---
    if '-' in first_ts_str and ':' in first_ts_str:
        df['Timestamp'] = pd.to_datetime(df['Timestamp'], errors='coerce')
        df.dropna(subset=['Timestamp'], inplace=True)
        if not df.empty:
            start_time = df['Timestamp'].min()
            df['Elapsed Time (s)'] = (df['Timestamp'] - start_time).dt.total_seconds()
        return df

    # --- Case 2: Relative Timestamps (e.g., MM:SS.f) ---
    else:
        elapsed_seconds = []
        last_minutes = -1
        hour_offset_in_seconds = 0
        for ts_str in df['Timestamp']:
            try:
                parts = str(ts_str).split(':')
                minutes = int(parts[0])
                seconds_parts = parts[1].split('.')
                seconds = int(seconds_parts[0])
                # Handle cases with or without milliseconds
                ms_str = seconds_parts[1] if len(seconds_parts) > 1 else '0'
                ms = float(ms_str) / (10**len(ms_str))

                # Detect when the minutes "roll over" the hour mark
                if last_minutes != -1 and minutes < last_minutes:
                    hour_offset_in_seconds += 3600
                
                total_seconds = hour_offset_in_seconds + (minutes * 60) + seconds + ms
                elapsed_seconds.append(total_seconds)
                last_minutes = minutes
            except (ValueError, IndexError):
                # If parsing fails, mark as invalid
                elapsed_seconds.append(np.nan)
        
        df['Elapsed Time (s)'] = elapsed_seconds
        df.dropna(subset=['Elapsed Time (s)'], inplace=True)
        return df


def plot_from_csv():
    """
    Main function to load, process, and plot the selected CSV data.
    """
    # --- 1. File Selection ---
    root = tk.Tk()
    root.withdraw()
    root.attributes('-topmost', True)
    file_path = filedialog.askopenfilename(
        title="Select CSV File to Plot",
        filetypes=(("CSV files", "*.csv"), ("All files", "*.*"))
    )
    if not file_path:
        print("No file selected.")
        return

    # --- 2. Load and Process Data ---
    try:
        # keep_default_na=False ensures empty strings in 'Events' aren't read as NaN
        df = pd.read_csv(file_path, keep_default_na=False)
        print(f"Loaded data from: {os.path.basename(file_path)}")
    except Exception as e:
        print(f"Error loading file: {e}")
        return
        
    df = definitive_time_parser(df)

    # Calculate Power if it's missing
    if 'Power (W)' not in df.columns and 'R (V)' in df.columns and 'Frequency (Hz)' in df.columns:
        df['Power (W)'] = df.apply(
            lambda row: float(row['R (V)']) / get_responsivity(float(row['Frequency (Hz)'])) if row['R (V)'] != '' and row['Frequency (Hz)'] != '' else np.nan,
            axis=1
        )

    # Prepare dataframes for plotting, ensuring numeric types
    data_df = df[df['R (V)'] != ''].copy()
    data_df['R (V)'] = pd.to_numeric(data_df['R (V)'])
    if 'Power (W)' in data_df.columns:
        data_df['Power (W)'] = pd.to_numeric(data_df['Power (W)'])

    events_df = df[df['Events'] != ''].copy()


    # --- 3. User Choice ---
    choice = ""
    while choice not in ['r', 'p']:
        choice = input("Plot (R) value [V] or (P)ower [W]?: ").lower()

    # --- 4. Plotting ---
    fig, ax = plt.subplots(figsize=(16, 9))
    
    if choice == 'r':
        y_column, color, unit = 'R (V)', 'g', 'V'
        ax.plot(data_df['Elapsed Time (s)'], data_df[y_column], color=color, label='R (Magnitude)')
    else: # choice == 'p'
        y_column, color, unit = 'Power (W)', 'b', 'W'
        if y_column in data_df:
            ax.plot(data_df['Elapsed Time (s)'], data_df[y_column], color=color, label='Power')
        else:
            print(f"Column '{y_column}' not found. Cannot plot power.")
            return

    # --- 5. Formatting and Annotations ---
    ax.set_xlabel("Elapsed Time (s)")
    ax.set_ylabel(f"Value")
    ax.set_title(f"Data from {os.path.basename(file_path)}")
    ax.grid(True, linestyle=':')
    ax.yaxis.set_major_formatter(EngFormatter(unit=unit))

    # Event Tags
    if not events_df.empty:
        # Group events
        time_threshold = 5.0
        processed_events = []
        sorted_events = events_df.sort_values(by='Elapsed Time (s)')
        group = []
        for _, row in sorted_events.iterrows():
            if not group or (row['Elapsed Time (s)'] - group[-1]['time']) < time_threshold:
                group.append({'time': row['Elapsed Time (s)'], 'text': str(row['Events'])})
            else:
                avg_time = sum(e['time'] for e in group) / len(group)
                combined_text = ', '.join(e['text'] for e in group)
                processed_events.append({'time': avg_time, 'text': combined_text})
                group = [{'time': row['Elapsed Time (s)'], 'text': str(row['Events'])}]
        if group:
            avg_time = sum(e['time'] for e in group) / len(group)
            combined_text = ', '.join(e['text'] for e in group)
            processed_events.append({'time': avg_time, 'text': combined_text})

        # Plot events
        plt.draw()
        y_min, y_max = ax.get_ylim()
        y_range = y_max - y_min
        y_midpoint = y_min + y_range / 2
        high_lanes = [y_max - y_range * p for p in [0.1, 0.2, 0.3]]
        low_lanes = [y_min + y_range * p for p in [0.1, 0.2, 0.3]]
        h_idx, l_idx = 0, 0
        
        for event in processed_events:
            ax.axvline(x=event['time'], color='k', linestyle='--', lw=1)
            local_data = data_df[(data_df['Elapsed Time (s)'] > event['time'] - 2) & (data_df['Elapsed Time (s)'] < event['time'] + 2)]
            
            if not local_data.empty and local_data[y_column].mean() > y_midpoint:
                y_pos, va, l_idx = low_lanes[l_idx % len(low_lanes)], 'bottom', l_idx + 1
            else:
                y_pos, va, h_idx = high_lanes[h_idx % len(high_lanes)], 'top', h_idx + 1
                
            ax.text(event['time'], y_pos, event['text'].replace(", ", "\n"),
                    ha='center', va=va, bbox=dict(boxstyle='round,pad=0.5', fc='yellow', alpha=0.9))

    # --- 6. Cursors ---
    mplcursors.cursor(hover=True).connect(
        "add", lambda sel: sel.annotation.set(
            text=f"Time: {sel.target[0]:.2f} s\nValue: {sel.target[1]:.3e} {unit}",
            bbox=dict(boxstyle='round,pad=0.5', fc='lightblue')
        )
    )

    plt.tight_layout()
    plt.show()

if __name__ == "__main__":
    plot_from_csv()

