"""The "What's blocking client X?" assistant (Phase 7c; ADR 0019).

Facts first: code decides what is asked and reads the data; the model only classifies the
question into a fixed intent and then words an answer from a fact sheet that code built.
Every claim must cite facts, and every number must appear in the facts it cites.
"""
