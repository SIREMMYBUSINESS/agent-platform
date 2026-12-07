from types import SimpleNamespace

from app.services.scheduling_service import SchedulingService
from app.services.voice_booking_service import VoiceBookingService


def test_voice_booking_service_selection_prompt_is_french():
    prompt = VoiceBookingService._service_selection_prompt(
        [SimpleNamespace(name="Consultation"), SimpleNamespace(name="Follow-up")],
        language="fr",
    )
    assert prompt.startswith("Quel service souhaitez-vous réserver ?")
    assert "1) Consultation" in prompt
    assert "2) Follow-up" in prompt
    assert "Dites le numéro" in prompt


def test_scheduling_service_accepts_french_confirmation_and_numbered_choice():
    assert SchedulingService.is_confirmation("Oui, je confirme")
    assert SchedulingService.selection_index("option 2") == 1
