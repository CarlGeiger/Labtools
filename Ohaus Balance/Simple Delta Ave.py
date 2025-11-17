# -*- coding: utf-8 -*-
"""
Created on Wed Oct  8 14:04:27 2025

@author: cgeiger
"""

import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
import tkinter as tk
from tkinter import filedialog
import csv

def main():
    """
    Performs a naive averaging analysis by calculating the mean difference
    between OFF and ON pulse periods.
    """
    root = tk.Tk()
    root.withdraw()

    print("Please select your data file to analyze...")
    filepath = filedialog.askopenfilename(
        title="Select your data file",
        filetypes=(("CSV files", "*.csv"), ("All files", "*.*"))
    )
    if not filepath:
        print("No file selected. Exiting.")
        return
    print(f"File selected: {filepath}")

    # --- 1. Robust, Manual Event Finding ---
    all_on_events = []
    all_off_events = []

    print("\nManually scanning file for events...")
    try:
        with open(filepath, 'r', encoding='utf-8') as f:
            reader = csv.reader(f)
            header = next(reader)
            time_idx = header.index('Time (s)')
            event_idx = header.index('Event')

            for row in reader:
                try:
                    event_str = row[event_idx].strip()
                    if event_str == 'Pulse ON':
                        all_on_events.append(float(row[time_idx]))
                    elif event_str == 'Pulse OFF':
                        all_off_events.append(float(row[time_idx]))
                except (ValueError, IndexError):
                    continue
    except Exception as e:
        print(f"Critical error during manual file scan: {e}")
        return

    all_on_events.sort()
    all_off_events.sort()
    
    # --- 2. Load Full Data into Pandas for Averaging ---
    try:
        data_df = pd.read_csv(filepath, dtype={'Event': str})
        data_df['Weight (g)'] = pd.to_numeric(data_df['Weight (g)'], errors='coerce')
        data_df.dropna(subset=['Weight (g)'], inplace=True)
    except Exception as e:
        print(f"Error loading data into pandas for analysis: {e}")
        return

    deltas = []
    cycle_times = []

    print(f"\nFound {len(all_on_events)} 'Pulse ON' events and {len(all_off_events)} 'Pulse OFF' events.")
    print("Analyzing full ON-OFF cycles...")
    
    if len(all_on_events) == 0:
        print("\nError: Could not find any 'Pulse ON' events during the manual scan.")
        return

    # --- 3. Loop Through Cycles and Calculate Deltas ---
    for i in range(len(all_on_events)):
        on_start_time = all_on_events[i]

        next_off_times = [t for t in all_off_events if t > on_start_time]
        if not next_off_times:
            continue
        on_end_time = next_off_times[0]

        next_on_times = [t for t in all_on_events if t > on_end_time]
        if not next_on_times:
            continue
        off_end_time = next_on_times[0]

        on_period_data = data_df[(data_df['Time (s)'] >= on_start_time) & (data_df['Time (s)'] < on_end_time)]
        off_period_data = data_df[(data_df['Time (s)'] >= on_end_time) & (data_df['Time (s)'] < off_end_time)]

        if not on_period_data.empty and not off_period_data.empty:
            avg_on = on_period_data['Weight (g)'].mean()
            avg_off = off_period_data['Weight (g)'].mean()
            
            # *** SIGN FLIPPED HERE ***
            delta = avg_off - avg_on
            
            deltas.append(delta)
            cycle_times.append(on_start_time)

    if not deltas:
        print("\nCould not find any complete ON-OFF cycles to analyze.")
        return

    # --- 4. Calculate Final Statistics ---
    mean_delta = np.mean(deltas)
    std_delta = np.std(deltas)

    print("\n--- Naive Averaging Results ---")
    print(f"Number of cycles analyzed: {len(deltas)}")
    print(f"Average Mass Change (Off - On): {mean_delta:.6f} g")
    print(f"Standard Deviation:             ± {std_delta:.6f} g")

    # --- 5. Plotting Results ---
    plt.figure(figsize=(12, 6))
    plt.plot(cycle_times, deltas, 'o-', label='Measured Delta per Cycle')
    plt.axhline(mean_delta, color='r', linestyle='--', label=f'Mean: {mean_delta:.4f} g')
    plt.fill_between(plt.xlim(), mean_delta - std_delta, mean_delta + std_delta,
                     color='red', alpha=0.1, label=f'Std Dev: ± {std_delta:.4f} g')
    plt.title('Naive Averaging: Mass Change per Cycle (Off - On)')
    plt.xlabel('Time (s)')
    plt.ylabel('Mass Change (g)')
    plt.legend()
    plt.grid(True)
    plt.tight_layout()
    plt.show()

if __name__ == '__main__':
    main()