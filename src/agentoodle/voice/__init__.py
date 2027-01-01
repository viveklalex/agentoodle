"""Talking with the platform (docs/VOICE_PRD.md). The speech models run on the person's computer, in a process of their own (`server.py`), and no sound leaves it.

sounds.py     how a word is pronounced: a dictionary, and rules learned from it for every word it does not hold
speaking.py   text to sound: one model, any number of voices (mixed from those it has), speed and pitch
hearing.py    sound to text: when somebody speaks, what they say while they say it, and the whole sentence once they are done; the name it listens for
floor.py      who may be heard: one at a time, the person before everybody
server.py     the door for the page and the small window (WebSocket)
identity.py   names, tones and voices of the agents (in the platform, not in the speech process)
"""
