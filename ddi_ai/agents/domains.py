"""Domain profiles: how to research a subject in any field (Req 3.4, 6.7).

One :class:`DomainProfile` per :data:`~ddi_ai.agents.research_models.Domain`
value. The table is a fast path, not a whitelist: subjects it does not recognize
(``classify_program`` -> "other") are profiled by
:class:`ddi_ai.agents.subject_profiler.SubjectProfiler`, so a new subject needs
no code change. Editing :data:`PROFILES` only makes a field faster/deterministic.

* ``keywords`` classify a program name before research (:func:`classify_program`).
* ``query_templates`` phrase web searches for that field's authoritative sources.
* ``preferred_source_hints`` rank fetched pages (never used to invent sources).
* ``review_required`` / ``review_reason`` flag medical, legal, financial,
  psychological and safety-critical subjects for qualified human review.
* ``practice_style`` tells later sandbox/assessment tasks what practice fits.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from urllib.parse import urlsplit

from ddi_ai.agents.research_models import DOMAINS

REVIEW_REASON = "educational content only; requires qualified human review before publishing; not professional advice"

# Shared hints for academic / open-courseware sources.
_ACADEMIC = (".edu", "ocw", "openstax", "khanacademy", "libretexts")


@dataclass(frozen=True)
class DomainProfile:
    domain: str
    label: str
    keywords: tuple[str, ...]
    query_templates: tuple[str, ...]
    preferred_source_hints: tuple[str, ...]
    practice_style: str = "worked_exercises"
    review_required: bool = False
    review_reason: str | None = None

    def queries(self, program: str) -> list[str]:
        return [t.format(p=program) for t in self.query_templates]


def _review(label: str) -> str:
    return f"{label} topic: {REVIEW_REASON}"


PROFILES: dict[str, DomainProfile] = {
    p.domain: p
    for p in (
        DomainProfile(
            "software",
            "Software",
            (
                "python", "javascript", "typescript", "java", "c#", "c++", "golang", "rust", "ruby", "php",
                "swift", "kotlin", "html", "css", "react", "angular", "vue", "node.js", "nodejs", "django",
                "flask", "docker", "kubernetes", "linux", "git", "github", "devops", "jenkins", "ci/cd",
                "terraform", "ansible", "programming", "programming language", "software",
                "software engineering", "software development", "web development", "web design",
                "web applications", "computer science", "networking", "network management", "ccna",
                "comptia", "it support", "help desk", "rest api", "api", "apis", "bash", "powershell",
                "shell scripting", "windows server", "sysadmin", "system administration", "microservices",
                "mobile development", "android", "ios", "windows", "unix",
                # IT job-title phrases. They are longer than the generic "engineering"
                # keyword, so "DevOps Engineering ..." classifies as software, not
                # engineering. "systems engineering" is ambiguous (the INCOSE discipline
                # is classic engineering); DDI uses it for Windows/Linux/Unix server
                # work, so it lives here.
                "devops engineering", "devops engineer", "system engineering", "systems engineering",
                "systems administration", "site reliability engineering", "sre", "platform engineering",
                "information technology", "it infrastructure", "network engineering",
            ),
            (
                "{p} official documentation",
                "{p} getting started guide",
                "{p} core concepts",
                "{p} tutorial",
            ),
            ("docs.", "developer.", "readthedocs.io", "learn.microsoft.com", "/docs", "/documentation"),
            practice_style="sandbox",
        ),
        DomainProfile(
            "cloud",
            "Cloud",
            (
                "cloud", "cloud computing", "cloud architecture", "aws", "amazon web services", "azure",
                "gcp", "google cloud", "serverless", "openstack", "saas",
                # Longer than "system engineering" (software) and "engineering".
                "cloud engineering", "cloud system engineering", "cloud systems engineering",
                "cloud engineer", "solutions architect",
            ),
            (
                "{p} official documentation",
                "{p} getting started guide",
                "{p} core concepts",
                "{p} tutorial",
                "{p} certification exam guide",
            ),
            ("docs.aws.amazon.com", "learn.microsoft.com", "cloud.google.com/docs", "docs.", "/docs"),
            practice_style="sandbox",
        ),
        DomainProfile(
            "data",
            "Data",
            (
                "data", "data science", "data analysis", "data analytics", "data engineering", "sql",
                "mysql", "postgresql", "database", "databases", "database management", "machine learning",
                "deep learning", "ai", "artificial intelligence", "big data", "power bi", "tableau", "excel",
                "pandas", "spark", "hadoop", "nlp", "llm", "generative ai", "mlops",
                "machine learning engineering", "ml engineering",
            ),
            (
                "{p} official documentation",
                "{p} core concepts",
                "{p} tutorial",
                "{p} course syllabus",
                "{p} getting started guide",
            ),
            ("docs.", "/docs", "scikit-learn.org", "postgresql.org", *_ACADEMIC),
            practice_style="sandbox",
        ),
        DomainProfile(
            "security",
            "Security",
            (
                "security", "cybersecurity", "cyber security", "infosec", "information security",
                "penetration testing", "pentesting", "ethical hacking", "network security", "cissp",
                "security+", "soc analyst", "incident response", "cryptography", "malware", "firewall",
                "firewalls", "identity and access management", "access management", "digital forensics",
                "security engineering", "cyber security engineering",
            ),
            (
                "{p} fundamentals",
                "{p} certification exam objectives",
                "{p} framework overview",
                "{p} core concepts",
                "{p} official documentation",
            ),
            ("nist.gov", "cisa.gov", "owasp.org", "mitre.org", "sans.org", "docs.", ".edu"),
            practice_style="sandbox",
        ),
        DomainProfile(
            "engineering",
            "Engineering",
            (
                "engineering", "engineer", "civil", "civil engineering", "mechanical", "mechanical engineering",
                "structural", "structural engineering", "building", "construction", "electrical",
                "electrical engineering", "computer engineering", "chemical engineering", "thermodynamics",
                "cad", "autocad", "solidworks", "statics", "fluid mechanics", "circuits", "electronics",
                "robotics", "aerospace", "digital logic", "surveying",
            ),
            (
                "{p} fundamentals",
                "{p} university course syllabus",
                "{p} textbook topics",
                "{p} open courseware lecture notes",
                "{p} design codes and standards overview",
            ),
            (*_ACADEMIC, "nist.gov", "ieee.org", "asce.org", "asme.org"),
            practice_style="problem_sets",
        ),
        DomainProfile(
            "mathematics",
            "Mathematics",
            (
                "math", "maths", "mathematics", "calculus", "precalculus", "algebra", "linear algebra",
                "statistics", "geometry", "probability", "trigonometry", "discrete math",
                "discrete mathematics", "number theory", "differential equations", "arithmetic",
            ),
            (
                "{p} syllabus",
                "{p} theorems and concepts",
                "{p} open courseware",
                "{p} prerequisites",
                "{p} textbook table of contents",
            ),
            (*_ACADEMIC, "mathworld.wolfram.com", "dlmf.nist.gov"),
            practice_style="problem_sets",
        ),
        DomainProfile(
            "science",
            "Science",
            (
                "science", "physics", "chemistry", "biology", "food science", "microbiology", "ecology",
                "astronomy", "geology", "biochemistry", "genetics", "environmental science", "botany",
                "zoology", "neuroscience", "organic chemistry",
            ),
            (
                "{p} fundamentals",
                "{p} university course syllabus",
                "{p} textbook topics",
                "{p} open courseware lecture notes",
                "{p} key concepts",
            ),
            (*_ACADEMIC, "ncbi.nlm.nih.gov", "nasa.gov", "fda.gov", "usda.gov"),
            practice_style="lab_simulation",
        ),
        DomainProfile(
            "health",
            "Health",
            (
                "health", "healthcare", "nursing", "medicine", "medical", "anatomy", "physiology",
                "pharmacology", "nutrition", "public health", "first aid", "cpr", "dental", "epidemiology",
                "psychiatry", "physical therapy",
            ),
            (
                "{p} fundamentals",
                "{p} course syllabus",
                "{p} textbook topics",
                "{p} clinical guidelines overview",
                "{p} key concepts",
            ),
            ("ncbi.nlm.nih.gov", "nih.gov", "medlineplus.gov", "cdc.gov", "who.int", *_ACADEMIC),
            practice_style="case_analysis",
            review_required=True,
            review_reason=_review("Medical/health"),
        ),
        DomainProfile(
            "psychology",
            "Psychology",
            (
                "psychology", "cognitive", "cognitive psychology", "behavioral", "behavioural", "counseling",
                "counselling", "mental health", "developmental psychology", "social psychology",
            ),
            (
                "{p} introduction",
                "{p} key theories and concepts",
                "{p} course syllabus",
                "{p} textbook chapter outline",
                "{p} research methods overview",
            ),
            ("apa.org", "nimh.nih.gov", "ncbi.nlm.nih.gov", *_ACADEMIC),
            practice_style="scenario_roleplay",
            review_required=True,
            review_reason=_review("Psychology/mental health"),
        ),
        DomainProfile(
            "business",
            "Business",
            (
                "business", "management", "marketing", "accounting", "bookkeeping", "economics",
                "entrepreneurship", "leadership", "sales", "project management", "human resources",
                "supply chain", "operations management", "mba", "team building", "digital marketing",
            ),
            (
                "{p} fundamentals",
                "{p} key concepts and frameworks",
                "{p} course syllabus",
                "{p} textbook chapter outline",
                "{p} case studies",
            ),
            (*_ACADEMIC, "sba.gov", "hbr.org", "pmi.org"),
            practice_style="scenario_roleplay",
        ),
        DomainProfile(
            "finance",
            "Finance",
            (
                "finance", "financial", "personal finance", "investing", "investment", "investments",
                "banking", "trading", "stock market", "cryptocurrency", "insurance", "tax", "taxation",
                "wealth management", "retirement planning",
            ),
            (
                "{p} fundamentals",
                "{p} key concepts",
                "{p} course syllabus",
                "{p} textbook chapter outline",
                "{p} regulations overview",
            ),
            ("investor.gov", "sec.gov", "finra.org", "federalreserve.gov", "consumerfinance.gov", "cfainstitute.org",
             *_ACADEMIC),
            practice_style="worked_exercises",
            review_required=True,
            review_reason=_review("Financial"),
        ),
        DomainProfile(
            "law",
            "Law",
            (
                "law", "laws", "legal", "contract", "contracts", "contract law", "tort", "torts",
                "constitutional", "constitutional law", "criminal", "criminal law", "litigation", "paralegal",
                "jurisprudence", "statute", "statutes", "intellectual property", "civil law", "civil rights",
                "civil procedure", "privacy law", "health law", "medical law", "family law", "employment law",
                "business law", "corporate law", "tax law", "international law", "environmental law",
                "property law", "real estate law", "immigration law",
            ),
            (
                "{p} principles overview",
                "{p} key cases and doctrines",
                "{p} course syllabus",
                "{p} textbook chapter outline",
                "{p} statutes and rules overview",
            ),
            ("law.cornell.edu", "uscode.house.gov", "supremecourt.gov", "oyez.org", "justia.com", ".gov", ".edu"),
            practice_style="case_analysis",
            review_required=True,
            review_reason=_review("Legal"),
        ),
        DomainProfile(
            "humanities",
            "Humanities",
            (
                "philosophy", "ethics", "history", "literature", "english literature", "theology", "religion",
                "logic", "classics", "political science", "sociology", "anthropology", "art history",
                "humanities", "metaphysics", "epistemology",
            ),
            (
                "{p} introduction",
                "{p} major thinkers and texts",
                "{p} course syllabus",
                "{p} stanford encyclopedia",
                "{p} key concepts and debates",
            ),
            ("plato.stanford.edu", "iep.utm.edu", "britannica.com", "gutenberg.org", "loc.gov", ".edu", "ocw"),
            practice_style="essay_discussion",
        ),
        DomainProfile(
            "language",
            "Language",
            (
                "language", "languages", "spanish", "french", "german", "italian", "portuguese", "mandarin",
                "chinese", "japanese", "korean", "arabic", "english", "business english", "esl", "grammar",
                "vocabulary", "ielts", "toefl", "sign language", "asl", "linguistics",
            ),
            (
                "{p} grammar overview",
                "{p} beginner course syllabus",
                "{p} vocabulary and pronunciation guide",
                "{p} CEFR levels",
                "{p} learning guide",
            ),
            (".edu", "coe.int", "britishcouncil.org", "cervantes.es", "goethe.de"),
            practice_style="worked_exercises",
        ),
        DomainProfile(
            "arts",
            "Arts",
            (
                "art", "arts", "drawing", "painting", "sculpture", "music", "music theory", "photography",
                "graphic design", "interior design", "fashion design", "film", "filmmaking", "animation",
                "creative writing", "theater", "theatre", "dance",
            ),
            (
                "{p} fundamentals",
                "{p} techniques overview",
                "{p} course syllabus",
                "{p} history and major movements",
                "{p} key concepts",
            ),
            (".edu", "ocw", "khanacademy", "metmuseum.org", "moma.org", "tate.org.uk", "britannica.com"),
            practice_style="worked_exercises",
        ),
        DomainProfile(
            "education",
            "Education",
            (
                "education", "teaching", "pedagogy", "curriculum", "instructional design", "classroom",
                "classroom management", "early childhood", "special education", "e-learning",
            ),
            (
                "{p} principles overview",
                "{p} course syllabus",
                "{p} key theories and frameworks",
                "{p} best practices",
                "{p} textbook topics",
            ),
            (".edu", "ed.gov", "unesco.org", "ascd.org", "ocw"),
            practice_style="scenario_roleplay",
        ),
        DomainProfile(
            "trades",
            "Trades",
            (
                "plumbing", "welding", "electrician", "hvac", "carpentry", "masonry", "automotive", "auto repair",
                "mechanic", "machining", "cnc", "roofing", "pipefitting", "forklift", "cosmetology", "culinary",
                "culinary arts", "cooking",
            ),
            (
                "{p} fundamentals",
                "{p} safety standards",
                "{p} training curriculum",
                "{p} tools and techniques",
                "{p} apprenticeship program outline",
            ),
            ("osha.gov", "nccer.org", "bls.gov", ".edu", ".gov"),
            practice_style="worked_exercises",
            review_required=True,
            review_reason=_review("Safety-critical trade"),
        ),
        DomainProfile(
            "gemology",
            "Gemology",
            (
                "gemology", "gemmology", "gemstone", "gemstones", "gems", "diamonds", "diamond grading",
                "jewelry", "jewellery", "gem identification",
            ),
            (
                "{p} fundamentals",
                "{p} grading standards",
                "{p} identification techniques",
                "{p} course syllabus",
                "{p} key concepts",
            ),
            ("gia.edu", "gem-a.com", ".edu"),
            practice_style="worked_exercises",
        ),
        DomainProfile(
            "other",
            "General",
            (),
            (
                "{p} introduction",
                "{p} key concepts",
                "{p} course syllabus",
                "{p} fundamentals",
                "{p} tutorial",
            ),
            (*_ACADEMIC, "britannica.com", ".gov"),
            practice_style="worked_exercises",
        ),
    )
}

if set(PROFILES) != set(DOMAINS):  # pragma: no cover - guards edits to the table
    raise RuntimeError("every Domain value needs exactly one DomainProfile")


# ------------------------------------------------------------ classify


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().lower())


@lru_cache(maxsize=1)
def _keyword_patterns() -> tuple[tuple[str, str, re.Pattern[str]], ...]:
    """(domain, keyword, pattern) with word-boundary matching; table order is the tie-break."""
    out = []
    for domain, profile in PROFILES.items():
        for kw in profile.keywords:
            kw = _normalize(kw)
            pattern = re.compile(r"(?<![a-z0-9])" + re.escape(kw).replace(r"\ ", r"\s+") + r"(?![a-z0-9])")
            out.append((domain, kw, pattern))
    return tuple(out)


def classify_program(program_name: str) -> str:
    """Domain for a program name from keywords; "other" when nothing matches.

    Deterministic: the longest matching keyword wins (so "Software Engineering"
    is software, "Civil Engineering" is engineering and "Mental Health" is
    psychology rather than health); more matching keywords break ties, then
    table order. Keywords match whole words only ("art" does not match "start").
    """
    text = _normalize(program_name)
    if not text:
        return "other"
    best: dict[str, tuple[int, int]] = {}
    for domain, kw, pattern in _keyword_patterns():
        if pattern.search(text):
            longest, count = best.get(domain, (0, 0))
            best[domain] = (max(longest, len(kw)), count + 1)
    if not best:
        return "other"
    order = list(PROFILES)
    return max(best, key=lambda d: (best[d][0], best[d][1], -order.index(d)))


def profile_for(domain: str) -> DomainProfile:
    """Profile for ``domain``; raises ``ValueError`` for an unknown domain."""
    try:
        return PROFILES[domain]
    except KeyError:
        raise ValueError(f"unknown domain {domain!r}; expected one of {', '.join(PROFILES)}") from None


def is_known(domain: str | None) -> bool:
    """True when ``domain`` is a table domain with its own keywords (i.e. not "other")."""
    return domain is not None and domain != "other" and domain in PROFILES


def queries_for(program: str, domain: str | None = None) -> list[str]:
    """Search queries for ``program`` (classified when ``domain`` is None)."""
    return profile_for(domain or classify_program(program)).queries(program.strip())


# ------------------------------------------------------------ ranking


def is_preferred_source(url: str, hints: tuple[str, ...] | list[str]) -> bool:
    """True when ``url`` matches one of the profile's source hints.

    Hint forms: ``".edu"`` (top-level label, optionally followed by a country code, so
    ``mit.edu`` and ``unimelb.edu.au`` match but ``education.com`` does not), ``"docs."`` (host prefix),
    ``"cloud.google.com/docs"`` / ``"/docs"`` (host + path contains), ``"law.cornell.edu"``
    (host or a subdomain of it), ``"ocw"`` (any host label).
    """
    parts = urlsplit(url.strip().lower())
    host = (parts.hostname or "").removeprefix("www.")
    if not host:
        return False
    target = host + (parts.path or "")
    for hint in hints:
        hint = hint.lower()
        if "/" in hint:
            if hint in target:
                return True
        elif hint.startswith("."):
            labels, suffix = host.split("."), hint[1:]
            # ".edu" matches mit.edu and unimelb.edu.au, not cornell.edu.example.com.
            if labels[-1] == suffix or (len(labels) >= 2 and labels[-2] == suffix and len(labels[-1]) == 2):
                return True
        elif hint.endswith("."):
            if host.startswith(hint) or "." + hint in host:
                return True
        elif "." in hint:
            if host == hint or host.endswith("." + hint):
                return True
        elif hint in host.split("."):
            return True
    return False


__all__ = [
    "PROFILES",
    "REVIEW_REASON",
    "DomainProfile",
    "classify_program",
    "is_known",
    "is_preferred_source",
    "profile_for",
    "queries_for",
]
