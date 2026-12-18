"""The cognitive core: one episodic log and world graph, perception of the workspace, attention, goals, proactive
suggestions, consolidation, compiled skills, hypotheses and calibration, undo and earned autonomy.

Most of it runs WITHOUT the language model (hashing, parsing, graph walks, statistics); the model is spent only on the
few items attention selects, inside a compute budget that always yields to the person's own jobs. See kernel.py.
"""
