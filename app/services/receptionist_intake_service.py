"""Deterministic receptionist intent and appointment entity extraction."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, time
import re

from app.services.scheduling_service import SchedulingService


@dataclass(frozen=True)
class ReceptionistIntakeResult:
    intent: str
    priority: str
    entities: dict


class ReceptionistIntakeService:
    WEEKDAYS = {
        "monday": 0, "lunes": 0, "tuesday": 1, "martes": 1,
        "wednesday": 2, "miércoles": 2, "miercoles": 2,
        "thursday": 3, "jueves": 3, "friday": 4, "viernes": 4,
        "saturday": 5, "sábado": 5, "sabado": 5, "sunday": 6, "domingo": 6,
        "lundi": 0, "mardi": 1, "mercredi": 2, "jeudi": 3,
        "vendredi": 4, "samedi": 5, "dimanche": 6,
    }
    REASON_PATTERN = re.compile(r"\b(?:because|reason is|porque|la razón es|la razon es|parce que|la raison est)\s+([^.!?]{1,240})", re.I)
    DATE_PATTERN = re.compile(r"\b(20\d{2}-\d{2}-\d{2})\b")

    def classify(self, text: str, *, service_names: tuple[str, ...] = ()) -> ReceptionistIntakeResult:
        normalized = " ".join(text.casefold().split())
        if any(term in normalized for term in (
            "urgent", "emergency", "asap", "immediately", "severe pain", "can't breathe",
            "cannot breathe", "fire", "unsafe", "threat", "bleeding",
            "urgente", "emergencia", "lo antes posible", "dolor intenso",
            "no puedo respirar", "no puedo respirar bien", "sangrado", "incendio", "amenaza",
            "urgence", "urgent", "urgences", "douleur intense", "je ne peux pas respirer", "saignement", "incendie",
        )):
            intent, priority = "urgent", "urgent"
        elif SchedulingService.is_confirmation(text):
            intent, priority = "appointment_confirmation", "routine"
        elif any(term in normalized for term in (
            "appointment", "schedule", "booking", "book", "reschedule",
            "cita", "reservar", "reserva", "agendar", "programar", "reprogramar",
            "rendez-vous", "prendre rendez-vous", "réserver", "reservation", "réservation", "planifier",
        )):
            intent, priority = "appointment", "routine"
        elif any(term in normalized for term in (
            "business hours", "opening hours", "open", "close",
            "horario", "horarios", "abre", "abierto", "cierra", "cerrado",
            "horaires", "heure ouverture", "ouvert", "ouverte", "fermé", "fermée",
        )):
            intent, priority = "business_hours", "routine"
        elif "?" in text or normalized.startswith((
            "what ", "when ", "where ", "who ", "how ", "why ", "do you ", "can you ",
            "qué ", "que ", "cuándo ", "cuando ", "dónde ", "donde ", "quién ", "quien ",
            "cómo ", "como ", "por qué ", "por que ", "puede ", "tienen ",
            "pourquoi ", "comment ", "quand ", "où ", "ou ", "qui ", "est-ce ", "avez-vous ", "pouvez-vous ",
        )):
            intent, priority = "question", "routine"
        else:
            intent, priority = "unknown", "routine"

        entities: dict = {}
        date_match = self.DATE_PATTERN.search(text)
        if date_match:
            try:
                entities["date_preference"] = date.fromisoformat(date_match.group(1)).isoformat()
            except ValueError:
                pass
        for day, weekday in self.WEEKDAYS.items():
            if re.search(rf"\b{day}\b", normalized):
                entities["weekday_preference"] = weekday
                break
        for label, bounds in (
            ("morning", (time(6), time(12))),
            ("afternoon", (time(12), time(17))),
            ("evening", (time(17), time(22))),
        ):
            spanish_phrases = {
                "morning": ("por la mañana", "en la mañana", "por la manana", "en la manana", "le matin", "matin"),
                "afternoon": ("por la tarde", "en la tarde", "apres-midi", "après-midi"),
                "evening": ("por la noche", "en la noche", "le soir", "soir"),
            }[label]
            if label in normalized or any(phrase in normalized for phrase in spanish_phrases):
                entities["time_preference"] = [bound.isoformat() for bound in bounds]
                break
        matched_service = next((name for name in service_names if name.casefold() in normalized), None)
        if matched_service:
            entities["service_type"] = matched_service
        reason_match = self.REASON_PATTERN.search(text)
        if reason_match:
            reason = " ".join(reason_match.group(1).split())
            entities["reason"] = re.sub(r"^of\s+", "", reason, flags=re.I)[:240]
        return ReceptionistIntakeResult(intent, priority, entities)


__all__ = ["ReceptionistIntakeResult", "ReceptionistIntakeService"]
