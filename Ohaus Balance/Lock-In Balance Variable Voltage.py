# -*- coding: utf-8 -*-
"""
Created on Fri Oct  3 15:59:27 2025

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
    print(f"    -> Signal Freq: {signal_hz:.3f} Hz, Smart Cutoff Freq: {cutoff_hz:.3f} Hz")
    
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
        
        # --- CORRECTION APPLIED HERE ---
        correction_factor = np.pi / 2.0
        
        corrected_mean = np.mean(stable_region) * correction_factor
        corrected_std = np.std(stable_region) * correction_factor
        return corrected_mean, corrected_std
    else:
        return np.nan, np.nan

def main():
    """Main function to run the lock-in analysis on variable voltage data."""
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

    print("\nFinding voltage segments...")
    voltage_events = data_df[data_df['Event'].str.contains("Set V =", na=False)].copy()
    voltage_events['Voltage'] = voltage_events['Event'].str.extract(r'(\d+\.?\d*)').astype(float)
    
    if voltage_events.empty:
        print("No 'Set V' events found. Running analysis on the whole file.")
        voltage_events = pd.DataFrame([{'Time (s)': data_df['Time (s)'].iloc[0], 'Voltage': 0.0}])
    else:
        print(f"Found {len(voltage_events)} voltage change events.")
    
    results = []
    for i in range(len(voltage_events)):
        start_event = voltage_events.iloc[i]
        start_time = start_event['Time (s)']
        voltage = start_event['Voltage']
        
        end_time = data_df['Time (s)'].iloc[-1]
        if i + 1 < len(voltage_events):
            end_time = voltage_events.iloc[i+1]['Time (s)']
            
        print(f"\nAnalyzing segment: {voltage:.1f}V (from {start_time:.2f}s to {end_time:.2f}s)")
        
        segment_df = data_df[(data_df['Time (s)'] >= start_time) & (data_df['Time (s)'] < end_time)]
        
        if len(segment_df) > 10:
            mean_force, std_dev = analyze_segment(segment_df)
            if not np.isnan(mean_force):
                results.append({
                    'Voltage (V)': voltage, 'V_squared': voltage**2,
                    'Mass Change (g)': mean_force, 'Std Dev (g)': std_dev
                })

    if not results:
        print("\nAnalysis complete, but no valid data segments with pulses were found.")
        return
        
    results_df = pd.DataFrame(results)
    print("\n--- Corrected Analysis Results ---")
    print(results_df.to_string(index=False))

    # Plotting
    if len(results_df) > 1 and results_df['Voltage (V)'].iloc[0] != 0.0:
        fig, axs = plt.subplots(1, 2, figsize=(14, 6))
        fig.suptitle('Corrected Mass Change vs. Applied Voltage', fontsize=16)

        k_theoretical = 1.624e-7
        v_theory = np.linspace(0, results_df['Voltage (V)'].max(), 200)
        m_theory = k_theoretical * v_theory**2

        axs[0].errorbar(results_df['Voltage (V)'], results_df['Mass Change (g)'], 
                        yerr=results_df['Std Dev (g)'], fmt='o', capsize=5, label='Measured Data')
        axs[0].plot(v_theory, m_theory, 'g--', label='Theoretical m(V)')
        axs[0].set_title('Mass Change vs. Voltage')
        axs[0].set_xlabel('Applied Voltage (V)'); axs[0].set_ylabel('Mass Change (g)'); axs[0].grid(True); axs[0].legend()

        axs[1].errorbar(results_df['V_squared'], results_df['Mass Change (g)'], 
                        yerr=results_df['Std Dev (g)'], fmt='o', capsize=5, label='Measured Data')
        axs[1].plot(v_theory**2, m_theory, 'g--', label=f'Theoretical (k={k_theoretical:.3e})')

        x_data_raw = results_df['V_squared'].values; y_data_raw = results_df['Mass Change (g)'].values
        x_data = x_data_raw[:, np.newaxis]
        m, _, _, _ = np.linalg.lstsq(x_data, y_data_raw, rcond=None); slope = m[0]
        ss_res = np.sum((y_data_raw - (slope * x_data_raw))**2)
        ss_tot = np.sum((y_data_raw - np.mean(y_data_raw))**2)
        r_squared = 1 - (ss_res / ss_tot)
        fit_x = np.linspace(0, x_data_raw.max(), 100); fit_y = slope * fit_x
        fit_label = (f'Experimental Fit (y = {slope:.3e}x)\n$R^2$ = {r_squared:.4f}')
        axs[1].plot(fit_x, fit_y, 'r--', label=fit_label)
        
        axs[1].set_title('Mass Change vs. Voltage²')
        axs[1].set_xlabel('Voltage² (V²)'); axs[1].grid(True); axs[1].legend()

        plt.tight_layout(rect=[0, 0.03, 1, 0.95])
    
    plt.show()

if __name__ == '__main__':
    main()