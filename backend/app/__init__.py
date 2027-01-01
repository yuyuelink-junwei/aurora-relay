"""AuroraRelay commercial IoT backend.

FastAPI application: user auth, device management, pairing, MQTT bridge and
Home Assistant discovery. Single-process (uvicorn workers=1) because the MQTT
bridge keeps in-memory subscriptions.
"""
__version__ = "1.2.0"
