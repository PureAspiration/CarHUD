"""Turns the downloaded camera data (speed_cameras_all_formatted.json) into everything CarHUD needs.

Download the data first, then: python run_all.py [--refresh]
"""
import os
import subprocess
import sys

python_executable = sys.executable  # This is the Python interpreter running run_all.py
os.chdir(os.path.dirname(os.path.abspath(__file__)))  # The scripts use paths relative to this folder

print("Running formatted_to_geojson.py...")
subprocess.run([python_executable, "formatted_to_geojson.py"], check=True)

print("Moving the camera file to data_processor/src...")
os.replace("nz_speed_cameras_geojson.json", "../data_processor/src/nz_speed_cameras_geojson.json")

print("Running section_controls.py...")
subprocess.run([python_executable, "section_controls.py"], check=True)

print("Running approach_paths.py...")
subprocess.run([python_executable, "approach_paths.py"] + sys.argv[1:], check=True)

print("All scripts completed successfully.")
