"""ttylib - FSK modem library shared by ECOTEL Modem Studio and ELIZATTY.

Nothing in this package knows about either application.  Only ``gui_common``
imports Tk and only ``audio_io`` touches PortAudio, so everything else can be
tested without a screen or a sound card.
"""
__version__ = "1.0.0"
