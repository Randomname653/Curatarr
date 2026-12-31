"""Every prompt text of the app, one file per area.

Above each text: who reads it, what is filled in, and why it is worded so
("no reason on record" where nobody knows). The code that calls a model stays
in services; it imports the text from here. tests/test_prompt_home.py keeps
new prompts from growing elsewhere.
"""
