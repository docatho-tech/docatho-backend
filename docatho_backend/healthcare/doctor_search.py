"""Turn what a patient types into the specialities they mean.

Patients search the way they speak: "children doctor near me", "skin doctor",
"dermatalogist". The doctor list only matched the literal text, so a misspelt
or everyday word returned nothing. This maps each word, after a typo-tolerant
match, to a substring of the speciality names stored on prod (both the
`MedicalSpecialty` rows and the free text in `Provider.specialty`, which says
"Orthopedic" where the table says "Orthopedic Surgeon" — hence stems).
"""

from __future__ import annotations

import difflib
import re

# Word a patient might type -> stem matched (icontains) against speciality names.
WORD_TO_SPECIALTY: dict[str, str] = {
    # paediatrics
    "child": "pediatric", "children": "pediatric", "childrens": "pediatric",
    "kid": "pediatric", "kids": "pediatric", "baby": "pediatric",
    "babies": "pediatric", "infant": "pediatric", "newborn": "pediatric",
    "pediatrician": "pediatric", "paediatrician": "pediatric",
    "pediatric": "pediatric", "paediatric": "pediatric", "bal": "pediatric",
    # skin
    "skin": "dermatolog", "hair": "dermatolog", "acne": "dermatolog",
    "pimple": "dermatolog", "rash": "dermatolog", "dermatologist": "dermatolog",
    "derma": "dermatolog",
    # teeth
    "teeth": "dentist", "tooth": "dentist", "dental": "dentist",
    "dentist": "dentist", "gum": "dentist", "gums": "dentist",
    # heart
    "heart": "cardiolog", "cardiac": "cardiolog", "cardiologist": "cardiolog",
    # eye
    "eye": "ophthalmolog", "eyes": "ophthalmolog", "vision": "ophthalmolog",
    "ophthalmologist": "ophthalmolog",
    # women
    "women": "gynec", "woman": "gynec", "lady": "gynec", "ladies": "gynec",
    "pregnancy": "gynec", "pregnant": "gynec", "period": "gynec",
    "periods": "gynec", "gynecologist": "gynec", "gynaecologist": "gynec",
    "gyno": "gynec",
    # bone
    "bone": "orthop", "bones": "orthop", "joint": "orthop", "joints": "orthop",
    "knee": "orthop", "back": "orthop", "fracture": "orthop",
    "orthopedic": "orthop", "orthopaedic": "orthop", "ortho": "orthop",
    # ent
    "ear": "ent specialist", "nose": "ent specialist", "throat": "ent specialist",
    "ent": "ent specialist",
    # stomach
    "stomach": "gastro", "gastric": "gastro", "acidity": "gastro",
    "liver": "gastro", "digestion": "gastro", "gastroenterologist": "gastro",
    # nerves / mind
    "brain": "neurolog", "nerve": "neurolog", "nerves": "neurolog",
    "migraine": "neurolog", "neurologist": "neurolog",
    "mental": "psychiatr", "depression": "psychiatr", "anxiety": "psychiatr",
    "psychiatrist": "psychiatr",
    # others
    "kidney": "nephrolog", "nephrologist": "nephrolog",
    "sugar": "endocrin", "diabetes": "endocrin", "thyroid": "endocrin",
    "hormone": "endocrin", "endocrinologist": "endocrin",
    "lung": "pulmonolog", "lungs": "pulmonolog", "breathing": "pulmonolog",
    "asthma": "pulmonolog", "pulmonologist": "pulmonolog",
    "urine": "urolog", "urinary": "urolog", "urologist": "urolog",
    "cancer": "oncolog", "oncologist": "oncolog",
    "physio": "physiotherap", "physiotherapy": "physiotherap",
    "physiotherapist": "physiotherap",
    "diet": "dietitian", "dietitian": "dietitian", "nutrition": "dietitian",
    "nutritionist": "dietitian", "weight": "dietitian",
    "ayurveda": "ayurved", "ayurvedic": "ayurved",
    "homeopathy": "homeopath", "homeopathic": "homeopath", "homoeopathy": "homeopath",
    "fever": "general physician", "general": "general physician",
    "physician": "general physician", "gp": "general physician",
    "surgeon": "surgeon", "surgery": "surgeon",
    "plastic": "plastic surgeon", "rheumatologist": "rheumatolog",
    "arthritis": "rheumatolog",
}

# Words that carry no meaning for the match. "doctor" and "specialist" alone
# would otherwise match every biography.
FILLER = {
    "doctor", "doctors", "dr", "specialist", "specialists", "near", "me",
    "nearby", "best", "good", "top", "for", "a", "an", "the", "in", "my",
    "of", "clinic", "hospital", "find", "show", "around",
}

_VOCAB = list(WORD_TO_SPECIALTY)


def _closest(word: str) -> str | None:
    if word in WORD_TO_SPECIALTY:
        return WORD_TO_SPECIALTY[word]
    # Short words have too few letters for a ratio to mean anything: "ent"
    # would otherwise drift to "eye".
    if len(word) < 4:
        return None
    match = difflib.get_close_matches(word, _VOCAB, n=1, cutoff=0.8)
    return WORD_TO_SPECIALTY[match[0]] if match else None


def parse_doctor_query(term: str) -> tuple[list[str], str]:
    """Return (speciality stems, remaining free text).

    The free text is what is left after filler and speciality words are
    removed — usually a doctor's name or a city — and is matched the old way.
    """
    words = re.findall(r"[a-z]+", (term or "").lower())
    stems: list[str] = []
    rest: list[str] = []
    for word in words:
        if word in FILLER:
            continue
        stem = _closest(word)
        if stem:
            if stem not in stems:
                stems.append(stem)
        else:
            rest.append(word)
    return stems, " ".join(rest)


if __name__ == "__main__":
    assert parse_doctor_query("Children doctor near me") == (["pediatric"], "")
    assert parse_doctor_query("skin doctor near me") == (["dermatolog"], "")
    assert parse_doctor_query("dermatalogist") == (["dermatolog"], "")
    assert parse_doctor_query("peadiatrician") == (["pediatric"], "")
    assert parse_doctor_query("gynacologist raipur") == (["gynec"], "raipur")
    assert parse_doctor_query("ENT") == (["ent specialist"], "")
    assert parse_doctor_query("Dr Sharma") == ([], "sharma")
    print("ok")
