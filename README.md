## Live Bus Tracker
A lightweight Streamlit web app for monitoring **live MBTA bus locations**, **routes**, and **arrival times** around MIT.

Built so I can quickly see my common routes and visualize live buses on a map.

## Features
- **Live vehicle map** using PyDeck + MBTA API  
- **Next-arrival times** for selected stops  
- **Route list** auto-fetched from MBTA  
- **Per-route stop lookup**  
- **Caching** for speed  

## Installation
pip install -r requirements.txt
streamlit run bussy.py
