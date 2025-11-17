# -*- coding: utf-8 -*-
"""
Created on Tue Sep  9 14:40:12 2025

@author: cgeiger
"""

import pandas as pd
import matplotlib.pyplot as plt
import tkinter as tk
from tkinter import filedialog
import os
import sys

def analyze_balance_data():
    """
    Opens a file dialog to select a CSV, then loads, analyzes, and plots the data,
    including event tags.
    """
    root = tk.Tk()
    root.attributes("-topmost", True)
    root.withdraw()
    
    script_dir = os.path.dirname(os.path.abspath(sys.argv[0]))
    filepath = filedialog.askopenfilename(
        initialdir=script_dir,
        title="Select a Balance Data CSV File",
        filetypes=[("CSV files", "*.csv"), ("All files", "*.*")]
    )
    
    if not filepath:
        print("No file selected. Exiting.")
        return
        
    print(f"Loading data from: {filepath}")

    try:
        # Load the entire dataset
        df = pd.read_csv(filepath)

        # --- Prepare Data for Plotting and Analysis ---

        # 1. Prepare weight data (ignore rows that are events)
        weight_df = df.dropna(subset=['Weight (g)']).copy()
        # Ensure data types are correct for plotting
        weight_df['Time (s)'] = pd.to_numeric(weight_df['Time (s)'])
        weight_df['Weight (g)'] = pd.to_numeric(weight_df['Weight (g)'])


        # 2. Prepare event data (ignore rows that are weight measurements)
        event_df = df.dropna(subset=['Event']).copy()
        event_df = event_df[event_df['Event'].astype(str).str.strip() != '']
        event_df['Time (s)'] = pd.to_numeric(event_df['Time (s)'])


        # --- Statistical Analysis ---
        if not weight_df.empty:
            time_diffs = weight_df['Time (s)'].diff().dropna()
            avg_sampling_rate = 1 / time_diffs.mean()
            
            print("\n--- Data Analysis ---")
            print(f"Total Data Points: {len(weight_df)}")
            print(f"Duration: {weight_df['Time (s)'].iloc[-1] - weight_df['Time (s)'].iloc[0]:.2f} seconds")
            print(f"Average Sampling Rate: {avg_sampling_rate:.2f} Hz")
            print(f"Max Weight: {weight_df['Weight (g)'].max():.5f} g")
            print(f"Min Weight: {weight_df['Weight (g)'].min():.5f} g")
            print(f"Average Weight: {weight_df['Weight (g)'].mean():.5f} g")
            print("-" * 21)
        else:
            print("No weight data found to analyze.")
            
        if not event_df.empty:
             print(f"Found {len(event_df)} events.")
        else:
            print("No events found.")


        # --- Plotting ---
        fig, ax = plt.subplots(figsize=(12, 7))
        
        # Plot the main weight data
        ax.plot(weight_df['Time (s)'], weight_df['Weight (g)'], label='Weight')

        # Plot the event markers and text
        if not event_df.empty:
            y_min, y_max = ax.get_ylim()
            y_text_pos = y_max * 0.98

            for index, row in event_df.iterrows():
                event_time = row['Time (s)']
                event_text = row['Event']
                # Draw black dotted line as requested
                ax.axvline(x=event_time, color='k', linestyle='--', linewidth=1)
                ax.text(event_time, y_text_pos, event_text, 
                        rotation=90, verticalalignment='top',
                        bbox=dict(boxstyle='round', facecolor='gold', alpha=0.7))

        ax.set_title(f'Balance Data Analysis\n({os.path.basename(filepath)})')
        ax.set_xlabel('Time (seconds)')
        ax.set_ylabel('Weight (g)')
        ax.grid(True, linestyle=':', alpha=0.6)
        ax.legend()
        plt.tight_layout()
        plt.show()

    except FileNotFoundError:
        print(f"Error: The file '{filepath}' was not found.")
    except Exception as e:
        print(f"An error occurred: {e}")

if __name__ == '__main__':
    analyze_balance_data()

