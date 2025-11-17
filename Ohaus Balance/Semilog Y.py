# -*- coding: utf-8 -*-
"""
Created on Thu Oct 16 10:35:08 2025

@author: cgeiger
"""

import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
from scipy.signal import butter, filtfilt
import tkinter as tk
from tkinter import filedialog
import re

def generate_dynamic_reference(signal_time, event_times):
    """Generates sine and cosine reference signals based on event timestamps."""
    if len(event_times) < 2:
        return np.zeros_like(signal_time), np.zeros_like(signal_time)
    indices = np.searchsorted(event_times, signal_time, side='right') - 1
    indices = np.clip(indices, 0, len(event_times) - 2)
    t_start = event_times[indices]
    t_end = event_times[indices + 1]
    delta_t = t_end - t_start
    delta_t[delta_t <= 0] = 1e-9
    progress = (signal_time - t_start) / delta_t
    phase = 2 * np.pi * progress
    return np.sin(phase), np.cos(phase)

def apply_low_pass_filter(data, cutoff_hz, sampling_rate, order=4):
    """Applies a low-pass Butterworth filter to the data."""
    nyquist = 0.5 * sampling_rate
    normal_cutoff = cutoff_hz / nyquist
    b, a = butter(order, normal_cutoff, btype='low', analog=False)
    filtered_data = filtfilt(b, a, data)
    return filtered_data

def analyze_segment(segment_df):
    """
    Performs the lock-in analysis on a single DataFrame segment
    and returns the corrected peak-to-peak amplitude.
    """
    signal_time = segment_df['Time (s)'].values
    signal_value = segment_df['Weight (g)'].values
    
    pulse_on_events = segment_df[segment_df['Event'] == 'Pulse ON']
    if len(pulse_on_events) < 5:
        return np.nan, np.nan

    event_times = np.unique(pulse_on_events['Time (s)'].values)
    signal_value_ac = signal_value - np.mean(signal_value)
    
    avg_pulse_period = np.mean(np.diff(event_times))
    if avg_pulse_period <= 0: return np.nan, np.nan
    signal_hz = 1 / avg_pulse_period
    cutoff_hz = max(signal_hz / 10.0, 0.001)
    
    ref_sin, ref_cos = generate_dynamic_reference(signal_time, event_times)
    x_channel = signal_value_ac * ref_sin
    y_channel = signal_value_ac * ref_cos

    time_diffs = np.diff(signal_time)
    if np.mean(time_diffs) <= 0: return np.nan, np.nan
    sampling_rate = 1 / np.mean(time_diffs)
    
    x_filtered = apply_low_pass_filter(x_channel, cutoff_hz, sampling_rate)
    y_filtered = apply_low_pass_filter(y_channel, cutoff_hz, sampling_rate)

    magnitude = 2 * np.sqrt(x_filtered**2 + y_filtered**2)

    settling_time_seconds = 5 / (2 * np.pi * cutoff_hz)
    settling_samples = int(settling_time_seconds * sampling_rate)
    
    if len(magnitude) > settling_samples:
        stable_region = magnitude[settling_samples:]
        correction_factor = np.pi / 2.0
        corrected_mean = np.mean(stable_region) * correction_factor
        corrected_std = np.std(stable_region) * correction_factor
        return corrected_mean, corrected_std
    else:
        return np.nan, np.nan

def main():
    """Main function to run analysis and generate a semi-log y plot."""
    root = tk.Tk()
    root.withdraw()

    filepath = filedialog.askopenfilename(
        title="Select your data file",
        filetypes=(("CSV files", "*.csv"), ("All files", "*.*"))
    )
    if not filepath: return
    print(f"File selected: {filepath}")

    try:
        data_df = pd.read_csv(filepath, dtype={'Event': str})
    except Exception as e:
        print(f"Error reading file: {e}"); return

    data_df['Event'] = data_df['Event'].fillna('').str.strip()
    data_df['Weight (g)'] = pd.to_numeric(data_df['Weight (g)'], errors='coerce')
    data_df['Weight (g)'].fillna(method='ffill', inplace=True)
    data_df.dropna(subset=['Weight (g)'], inplace=True)

    voltage_events = data_df[data_df['Event'].str.contains("Set V =", na=False)].copy()
    if voltage_events.empty:
        print("No 'Set V' events found. Cannot perform analysis."); return
        
    voltage_events['Voltage'] = voltage_events['Event'].str.extract(r'(\d+\.?\d*)').astype(float)
    
    results = []
    for i in range(len(voltage_events)):
        start_event = voltage_events.iloc[i]
        start_time, voltage = start_event['Time (s)'], start_event['Voltage']
        end_time = data_df['Time (s)'].iloc[-1]
        if i + 1 < len(voltage_events):
            end_time = voltage_events.iloc[i+1]['Time (s)']
            
        segment_df = data_df[(data_df['Time (s)'] >= start_time) & (data_df['Time (s)'] < end_time)]
        
        if len(segment_df) > 10:
            mean_force, std_dev = analyze_segment(segment_df)
            if not np.isnan(mean_force):
                results.append({
                    'Voltage (V)': voltage,
                    'Mass Change (g)': mean_force,
                    'Std Dev (g)': std_dev
                })

    if not results:
        print("\nAnalysis complete, but no valid data segments with pulses were found.")
        return
        
    results_df = pd.DataFrame(results)
    print("\n--- Corrected Analysis Results ---")
    print(results_df.to_string(index=False))

    # --- Plotting ---
    fig, ax = plt.subplots(figsize=(10, 7))
    fig.suptitle('Semi-Log Plot: Mass Change vs. Applied Voltage', fontsize=16)

    # --- Calculate the theoretical curve ---
    k_theoretical = 1.624e-7  # g/V^2
    v_theory = np.linspace(1, results_df['Voltage (V)'].max(), 200) # Start from 1V for log plot
    m_theory = k_theoretical * v_theory**2

    # Plot experimental data with error bars
    ax.errorbar(results_df['Voltage (V)'], results_df['Mass Change (g)'], 
                yerr=results_df['Std Dev (g)'], fmt='o', capsize=5, label='Measured Data')
    
    # Plot theoretical curve
    ax.plot(v_theory, m_theory, 'g--', label='Theoretical m(V)')
    
    # --- Set the Y-axis to a logarithmic scale ---
    ax.set_yscale('log')
    
    ax.set_title('Theory vs. Experiment')
    ax.set_xlabel('Applied Voltage (V)')
    ax.set_ylabel('Recovered Mass Change (g)')
    ax.grid(True, which="both", ls="--") # Use grid for both major and minor ticks
    ax.legend()

    plt.tight_layout(rect=[0, 0.03, 1, 0.95])
    plt.show()


if __name__ == '__main__':
    main()