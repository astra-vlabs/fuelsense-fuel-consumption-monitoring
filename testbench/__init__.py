"""Synthetic test bench: a physical model of the demonstration tank and its sensor.

It stands in for the water-tank rig when no hardware is attached: the node simulator
posts its readings to the live API, and the evaluation bootstrap uses it to build a
labelled dataset. Processing code (``fuelsense``) never imports this package.
"""
