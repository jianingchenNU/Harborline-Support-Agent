# ruff: noqa: PT018
"""detect_language: ISO 639-1 codes; blank or undecidable → "en"."""

from __future__ import annotations

from typing import Any

import pytest

from fakes.agent_api import agent_module

language: Any = agent_module("normalize.language")

SENTENCES = {
    "en": "Could you please tell me where our order is right now? The delivery was announced "
    "for last week and we are still waiting for the goods.",
    "de": "Könnten Sie mir bitte mitteilen, wo sich unsere Bestellung gerade befindet? Die "
    "Lieferung war für letzte Woche angekündigt und wir warten dringend auf die Ware.",
    "fr": "Pourriez-vous m'indiquer où se trouve actuellement notre commande ? La livraison "
    "était annoncée pour la semaine dernière et nous attendons toujours la marchandise.",
    "es": "¿Podrían decirme dónde se encuentra actualmente nuestro pedido? La entrega estaba "
    "anunciada para la semana pasada y todavía estamos esperando la mercancía.",
    "it": "Potreste dirmi dove si trova attualmente il nostro ordine? La consegna era stata "
    "annunciata per la settimana scorsa e stiamo ancora aspettando la merce.",
    "nl": "Kunt u mij alstublieft vertellen waar onze bestelling zich op dit moment bevindt? "
    "De levering was voor vorige week aangekondigd en wij wachten nog steeds op de goederen.",
    "pt": "Poderiam dizer-me onde se encontra neste momento a nossa encomenda? A entrega estava "
    "anunciada para a semana passada e ainda estamos à espera da mercadoria.",
    "zh": "请问我们的订单现在在哪里？送货原本预计在上周到达，我们仍然在等待这批货物。",  # noqa: RUF001
}


@pytest.mark.parametrize("code", sorted(SENTENCES))
def test_detects_the_language(code: str) -> None:
    assert language.detect_language(SENTENCES[code]) == code


@pytest.mark.parametrize("blank", ["", "   ", "\n\t\n", "1234 5678 !!! ???"])
def test_blank_or_undecidable_text_defaults_to_english(blank: str) -> None:
    assert language.detect_language(blank) == "en"


def test_result_is_a_lower_case_two_letter_code() -> None:
    for sentence in SENTENCES.values():
        code = language.detect_language(sentence)
        assert code == code.lower() and len(code) == 2
