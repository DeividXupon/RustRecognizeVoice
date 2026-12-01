"""Apply the configured identity providers to one bounded speaker sample."""

from threading import Event

from xupon.provider_chain import ProviderChain
from xupon.features.people.identification import SpeakerCancelled, SpeakerRecognizer


class SpeakerCascade(ProviderChain[SpeakerRecognizer | None]):
    """Advance only on service failure, accepting unknown and idle as valid results."""

    def identify(self, pcm: bytes, cancelled: Event, /) -> dict[str, str]:
        """Stop immediately for a superseded turn or a conclusive service response."""
        for name in self.names:
            if cancelled.is_set():
                raise SpeakerCancelled()
            try:
                api = self.get(name)
                assert api is not None
                fields = api.identify(pcm, cancelled)
                if fields["phase"] != "error" or name == self.last:
                    return fields
            except SpeakerCancelled:
                raise
            except Exception:
                if name == self.last:
                    raise
        raise AssertionError("empty chain")
