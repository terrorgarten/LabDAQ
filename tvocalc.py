import datetime

import numpy as np
from scipy.optimize import brentq


def generate_pt100_table():
    # --- Configuration ---
    t_min = 20
    t_max = 310
    num_points = 200

    # Coefficients from your Pt100TempPlugin
    # T = sum(Kn * (ln(R)^n))
    Kn = np.array([9.35055, 39.4229, -35.1221, 21.4523, -6.1763, 0.849805, -0.0262748])

    # --- Helper Functions ---
    def calculate_temp(r_ohms):
        """Calculates Temperature (K) from Resistance (Ohms) using the provided polynomial."""
        if r_ohms <= 0:
            return -1
        log_r = np.log(r_ohms)
        t_val = 0.0
        for i in range(len(Kn)):
            t_val += Kn[i] * (log_r ** i)
        return t_val

    def find_resistance_for_temp(target_temp):
        """
        Uses numerical root finding to find the Resistance (R)
        that results in the Target Temperature (T).
        """
        # We need to solve: calculate_temp(r) - target_temp = 0

        # At 20K, resistance is likely ~2-3 Ohms, so 10.0 was too high.
        try:
            r_val = brentq(lambda r: calculate_temp(r) - target_temp, 0.1, 400.0)
            return r_val
        except ValueError:
            return np.nan

    # --- Generate Data ---
    # Create linearly spaced temperature points
    temps = np.linspace(t_min, t_max, num_points)
    data_points = []

    for t in temps:
        r = find_resistance_for_temp(t)
        if not np.isnan(r):
            data_points.append((r, t))

    # --- Output Generation ---
    header = f"""Sensor Model:   PT100-CERN
Serial Number:  GEN-{datetime.date.today()}
Data Format:    4      (Ohms vs. Kelvin)
SetPoint Limit: {t_max:.1f}      (Kelvin)
Temperature coefficient:  2 (Positive)
Number of Breakpoints:   {len(data_points)}
No.   Units (Ohm)  Temperature (K)
"""
    print(header)

    for i, (r, t) in enumerate(data_points, start=1):
        print(f"{i:<5} {r:<10.5f} {t:<10.5f}")

if __name__ == "__main__":
    generate_pt100_table()
