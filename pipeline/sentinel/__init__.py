"""Sentinel's model pipeline.

Modules
  config     sectors, constants and file locations
  universe   which ten stocks represent each sector (refreshed quarterly from SPDR holdings)
  models     EGARCH, TimesFM, HMM regimes and PCA, shared with the Colab notebook
  track      the append-only forecast log and how it is scored
  output     JSON helpers for the files the website reads

Entry points live one level up: pipeline/update_universe.py, pipeline/update_sector.py,
pipeline/update_market.py and pipeline/update_globe_data.py.
"""
