"""Small valid recordings for upload and worker fixtures."""

import wave
from io import BytesIO


def wav_fixture(sample=0, frames=16):
    output = BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        wav.writeframes(bytes([sample, 0]) * frames)
    return output.getvalue()
