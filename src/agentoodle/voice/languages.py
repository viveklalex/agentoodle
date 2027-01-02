"""In which language one talks with the platform: the person chooses it in Profile. `hears`: what the recognizer is told to expect; of several it takes the one the sentence is in. `says`: for whoever finds the words.
`wait`: what is heard when the service of the model refuses for the moment: nobody else could find words then."""
from __future__ import annotations

USUAL = "en-IN"
_SCRIPT = ("Hindi words you write in Devanagari, never in Latin letters, because they are read aloud; English names and words that are usual in spoken Hindi may stand in Latin letters. Numbers, dates and times you write as words of the language you speak.")
WAIT = "One moment. The model is overloaded just now, I keep asking."
HELLO = "नमस्ते, मैं {name} हूँ। यह मेरी आवाज़ है।"
BUSY = "एक मिनट। मॉडल अभी बहुत व्यस्त है, मैं फिर से पूछ रहा हूँ।"
LANGUAGES = {
    "en-IN": {"name": "English (India)", "hears": ["en"], "says": "They speak Indian English. Speak English; names of people and places, and words as lakh, crore or prepone, mean what they mean in India."},
    "en-US": {"name": "English (US)", "hears": ["en"], "says": "Speak English."},
    "en-GB": {"name": "English (UK)", "hears": ["en"], "says": "Speak British English."},
    "hi": {"name": "Hindi", "hears": ["hi"], "wait": BUSY, "hello": HELLO, "says": f"Speak Hindi, as one talks every day and not as in a book. {_SCRIPT}"},
    "hi-en": {"name": "Hindi and English mixed", "hears": ["hi"], "wait": BUSY, "hello": HELLO,          # told to expect Hindi, it writes English sentences as English all the same
               "says": f"They go back and forth between Hindi and English. Answer the way the last sentence was spoken: English to English, Hindi to Hindi, mixed to mixed. {_SCRIPT}"},
    **{code: {"name": f"{name} (answers in English)", "hears": [code, "en"], "says": f"They speak {name}, or English. Understand it, and speak English: your voice cannot speak {name}."}
       for code, name in (("kn", "Kannada"), ("ta", "Tamil"), ("te", "Telugu"), ("ml", "Malayalam"))},
}


def of(code: str | None) -> dict:
    return {"wait": WAIT, **LANGUAGES.get(str(code or ""), LANGUAGES[USUAL])}
