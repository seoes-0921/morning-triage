"""조직도·내부규정 RAG — 조항 단위 색인과 BM25 검색.

역할 분리는 세 층이다.
  ① 판정(gate.py)  — 룰셋 `when` 조건과 원장만 보고 어떤 체크 항목이 걸리는지 정한다.
  ② 인용(rag.py)   — 걸린 항목마다 "어느 규정 제○조가, 어느 부서 소관인지"를 원문에서 찾는다.
  ③ 문장(judge.py) — 찾아온 조항을 인용해 카드 문안을 쓴다. 판정도 인용도 바꾸지 못한다.

색인은 `fixtures/rag/manifest.json`이 가리키는 문서에서 만든다.
  - `제○조` 제목이 있는 문서(내부규정·업무분장표)는 조항 단위로 자른다.
  - 발췌 문서(법령·지침 요약)는 줄 단위로 자른다.
검색은 외부 패키지 없이 순수 파이썬 BM25(한글 음절 2-gram 포함)로 한다.
같은 질의는 같은 순위를 돌려준다(동점은 chunk_id 순).
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .models import MAX_QUOTE_CHARS, Event, Rule

# 제목에 괄호가 겹칠 수 있어(예: `제4조 (총무(시설·계약) 담당부서 소관)`) 마지막 ')'까지 캔다.
ARTICLE_RE = re.compile(r"^제\s*(\d+)\s*조(?:\s*의\s*(\d+))?\s*(?:\((.*)\))?\s*$")
DEPT_RE = re.compile(r"^소관\s*:\s*(.+)$")
LINE_DEPT_RE = re.compile(r"^\d+\.\s*([^—]+?)\s*—")
TOKEN_RE = re.compile(r"[0-9a-z가-힣]+")

INDEX_REGULATIONS = "regulations"
INDEX_ORG = "org"

# 질의 확장 — 사건의 구조화 값(scope)을 문서에 쓰인 말로 옮긴다.
KIND_WORDS: dict[str, str] = {
    "construction": "공사 시공 설치 착공",
    "goods": "물품 구매 납품",
    "service": "용역",
    "outsourcing": "용역 외주 개발 도급",
    "software": "소프트웨어 개발 용역",
}
STAGE_WORDS: dict[str, str] = {
    "planning": "기획 착수 발주 전",
    "procurement": "발주 구매 품의",
    "contract": "계약 체결 계약서",
    "execution": "이행 수행 변경",
    "acceptance": "검수 준공 완료",
    "payment": "대금지급 지급",
}
FLAG_WORDS: dict[str, str] = {
    "equipment_included": "장비 설치 포함",
    "separate_bid_required": "분리발주 전기 정보통신 소방",
    "fire_work": "소방시설 착공신고 완공필증",
    "floor_load": "바닥하중 구조검토 중량",
    "ups": "전기 사용전검사 전기설비",
    "downtime_plan": "서비스 중단 백업",
    "security_zone": "보호구역 출입통제",
    "computer_room": "전산실 정보처리시설",
    "security_system": "정보보호시스템 보안장비",
    "commercial_sw": "상용 소프트웨어 분리발주 MAS",
    "maintenance_fee": "유지보수 요율",
    "license_expansion": "라이선스 증설 단가",
    "year_end_budget": "연말 예산 불용 집행",
    "cc_certification": "CC인증 KCMVP 보안적합성",
    "advance_payment": "선금보증서 선금",
    "task_review": "과업심의 대기업 참여제한 하도급",
    "supervision": "감리 전자정부법",
    "privacy_impact": "개인정보 영향평가",
    "ip_clause": "지식재산권 귀속 보안확약서",
    "scope_change": "변경계약 과업 변경",
    "exit_plan": "철수 계정 회수",
    "security_check": "반출 보안점검",
    "annual_renewal": "연간 용역 계약 공백",
    "resident_staff": "상주 인력 파견",
    "sla": "서비스 수준 감액",
    "price_adjust": "물가변동",
    "personal_data": "개인정보 위탁",
    "credit_info": "신용정보 위탁",
    "long_term_contract": "장기계속계약",
    "saas": "클라우드 SaaS 이용 절차",
    "gen_ai": "생성형 AI 인공지능",
    "overseas_transfer": "국외이전",
    "auto_renewal_card": "법인카드 해외결제 자동갱신",
    "per_user": "사용자 수 과금",
    "training_optout": "학습 opt-out",
    "data_return": "데이터 반환 파기",
    "annual_prepay": "연간 선납 선급비용",
}


def _clip(text: str) -> str:
    return " ".join(text.split())[:MAX_QUOTE_CHARS]


def _has_hangul(word: str) -> bool:
    return any("\uac00" <= ch <= "\ud7a3" for ch in word)


def tokenize(text: str) -> list[str]:
    """공백·기호로 나눈 단어 + 한글 음절 2-gram. 형태소 분석기 없이 조사 변화를 흡수한다."""
    tokens: list[str] = []
    for match in TOKEN_RE.finditer(text.lower()):
        word = match.group(0)
        if not word:
            continue
        tokens.append(word)
        if _has_hangul(word) and len(word) > 2:
            tokens.extend(word[i : i + 2] for i in range(len(word) - 1))
    return tokens


@dataclass(frozen=True)
class Chunk:
    """색인의 한 단위 — 내부규정이면 조항 하나, 발췌 문서면 줄 하나."""

    chunk_id: str
    doc_id: str
    doc_title: str
    url: str
    kind: str  # regulation | org | law | excerpt
    article: str
    article_title: str
    dept: str
    body: str

    @property
    def index_text(self) -> str:
        return " ".join(p for p in (self.doc_title, self.article, self.article_title, self.body) if p)

    def quote(self) -> str:
        return _clip(self.body)


@dataclass(frozen=True)
class Hit:
    chunk: Chunk
    score: float


@dataclass(frozen=True)
class Citation:
    """카드 근거·감사 로그로 나가는 인용 1건. `chunk_id`·`article`·`dept`가 근거 ID다."""

    chunk_id: str
    doc_id: str
    doc_title: str
    url: str
    article: str
    article_title: str
    dept: str
    quote: str
    score: float
    query: str
    index: str

    def as_evidence(self) -> dict[str, str]:
        return {
            "url": self.url,
            "quote": self.quote,
            "chunk_id": self.chunk_id,
            "doc": self.doc_title,
            "article": self.article,
            "dept": self.dept,
            "source": self.index,
        }

    def line(self) -> str:
        where = " ".join(p for p in (self.doc_title, self.article) if p)
        dept = f" · 소관 {self.dept}" if self.dept else ""
        return f'{where}{dept} — "{self.quote}" [{self.chunk_id} {self.score:.2f}]'


# --------------------------------------------------------------------------- #
# 색인 만들기 — 매니페스트가 가리키는 문서에서 조항·줄 단위로 자른다
# --------------------------------------------------------------------------- #
def load_manifest(root: Path) -> list[dict[str, Any]]:
    path = root / "fixtures" / "rag" / "manifest.json"
    with open(path, encoding="utf-8") as fh:
        return list(json.load(fh).get("documents") or [])


def _read_lines(root: Path, filename: str) -> list[str]:
    path = root / "fixtures" / "pages" / filename
    if not path.exists():
        return []
    return path.read_text(encoding="utf-8").splitlines()


def _article_chunks(doc: dict[str, Any], lines: list[str]) -> list[Chunk]:
    chunks: list[Chunk] = []
    article = ""
    article_title = ""
    body: list[str] = []
    dept = str(doc.get("default_dept") or "")
    # 목적·정의 조항은 체크 항목의 근거가 되지 않아 색인에서 뺀다(문서에는 남긴다).
    skip_titles = {"목적", "정의"}

    def flush() -> None:
        nonlocal article, article_title, body, dept
        if not article:
            return
        if article_title not in skip_titles:
            chunks.append(
                Chunk(
                    chunk_id=f"{doc['doc_id']}#{article}",
                    doc_id=str(doc["doc_id"]),
                    doc_title=str(doc["title"]),
                    url=str(doc["url"]),
                    kind=str(doc.get("kind", "")),
                    article=article,
                    article_title=article_title,
                    dept=dept,
                    body=" ".join(body).strip(),
                )
            )
        body = []
        dept = str(doc.get("default_dept") or "")

    for raw in lines[1:]:  # 첫 줄은 문서 제목
        line = raw.strip()
        if not line:
            continue
        match = ARTICLE_RE.match(line)
        if match:
            flush()
            article = f"제{int(match.group(1))}조"
            if match.group(2):
                article = f"{article}의{int(match.group(2))}"
            article_title = (match.group(3) or "").strip()
            continue
        dept_match = DEPT_RE.match(line)
        if dept_match:
            dept = dept_match.group(1).strip()
            continue
        body.append(line)
    flush()
    return chunks


def _line_chunks(doc: dict[str, Any], lines: list[str]) -> list[Chunk]:
    chunks: list[Chunk] = []
    number = 0
    for raw in lines[1:]:  # 첫 줄은 문서 제목
        line = raw.strip()
        if len(line) < 8:
            continue
        number += 1
        dept = str(doc.get("default_dept") or "")
        dept_match = LINE_DEPT_RE.match(line)
        if dept_match:
            dept = dept_match.group(1).strip()
        chunks.append(
            Chunk(
                chunk_id=f"{doc['doc_id']}#{number:02d}",
                doc_id=str(doc["doc_id"]),
                doc_title=str(doc["title"]),
                url=str(doc["url"]),
                kind=str(doc.get("kind", "")),
                article="",
                article_title="",
                dept=dept,
                body=line.lstrip("- ").strip(),
            )
        )
    return chunks


def load_chunks(root: Path) -> list[Chunk]:
    chunks: list[Chunk] = []
    for doc in load_manifest(root):
        lines = _read_lines(root, str(doc.get("file", "")))
        if not lines:
            continue
        if doc.get("articles"):
            chunks.extend(_article_chunks(doc, lines))
        else:
            chunks.extend(_line_chunks(doc, lines))
    return chunks


# --------------------------------------------------------------------------- #
# BM25
# --------------------------------------------------------------------------- #
class BM25Index:
    """순수 파이썬 BM25. Doc 수가 작아(수십~수백 청크) 색인은 프로세스 안에서 한 번만 만든다."""

    def __init__(self, chunks: list[Chunk], *, k1: float = 1.2, b: float = 0.75) -> None:
        self.chunks = list(chunks)
        self.k1 = k1
        self.b = b
        self._tfs: list[Counter[str]] = []
        self._lens: list[int] = []
        document_freq: Counter[str] = Counter()
        for chunk in self.chunks:
            tokens = tokenize(chunk.index_text)
            tf = Counter(tokens)
            self._tfs.append(tf)
            self._lens.append(len(tokens))
            document_freq.update(tf.keys())
        total = len(self.chunks)
        self._avg_len = (sum(self._lens) / total) if total else 0.0
        self._idf = {
            term: math.log(1 + (total - freq + 0.5) / (freq + 0.5))
            for term, freq in document_freq.items()
        }

    def score(self, query: str, position: int) -> float:
        tf = self._tfs[position]
        length = self._lens[position]
        norm = self.k1 * (1 - self.b + self.b * (length / self._avg_len if self._avg_len else 0.0))
        total = 0.0
        for term, query_count in Counter(tokenize(query)).items():
            count = tf.get(term)
            if not count:
                continue
            boost = min(query_count, 3)  # 제목을 세 번 반복한 가중을 3에서 자른다
            total += boost * self._idf.get(term, 0.0) * (count * (self.k1 + 1)) / (count + norm)
        return total

    def search(self, query: str, *, k: int = 3, min_score: float = 0.0) -> list[Hit]:
        scored = [
            Hit(chunk=chunk, score=self.score(query, position))
            for position, chunk in enumerate(self.chunks)
        ]
        kept = [hit for hit in scored if hit.score >= min_score and hit.score > 0]
        kept.sort(key=lambda hit: (-hit.score, hit.chunk.chunk_id))
        return kept[:k]


_INDEX_CACHE: dict[tuple[str, str], BM25Index] = {}
_CHUNK_CACHE: dict[str, dict[str, Chunk]] = {}


def chunks_by_id(root: Path | None = None) -> dict[str, Chunk]:
    """근거 ID(`chunk_id`)로 원문 조항을 다시 찾기 위한 사전 — 인용 검증에 쓴다."""
    resolved = str(root or _default_root())
    cached = _CHUNK_CACHE.get(resolved)
    if cached is None:
        cached = {chunk.chunk_id: chunk for chunk in load_chunks(Path(resolved))}
        _CHUNK_CACHE[resolved] = cached
    return cached


def chunk_text(chunk_id: str, root: Path | None = None) -> str:
    chunk = chunks_by_id(root).get(chunk_id)
    return chunk.body if chunk else ""


def get_index(name: str, root: Path) -> BM25Index:
    key = (str(root), name)
    cached = _INDEX_CACHE.get(key)
    if cached is not None:
        return cached
    chunks = load_chunks(root)
    if name == INDEX_ORG:
        # 조직도 검색은 소관 부서가 적힌 조항만 — 부서 없는 구조 조항은 규정 색인에만 둔다.
        chunks = [chunk for chunk in chunks if chunk.kind == "org" and chunk.dept]
    else:
        # 두 색인의 역할을 섬지 않게 한다: 규정 색인은 규정·법령, 조직도는 부서 소관.
        chunks = [chunk for chunk in chunks if chunk.kind != "org"]
    index = BM25Index(chunks)
    _INDEX_CACHE[key] = index
    return index


def reset_cache() -> None:
    _INDEX_CACHE.clear()
    _CHUNK_CACHE.clear()


# --------------------------------------------------------------------------- #
# 질의와 인용
# --------------------------------------------------------------------------- #
def build_query(rule: Rule, event: Event, index: str) -> str:
    """룰셋 항목과 사건의 구조화 값으로 질의문을 만든다 — 모델이 아니라 코드가 만든다.

    사건의 모든 플래그를 넣으면 그 사업의 다른 체크 항목(예: 바닥하중)이 1위로 올라온다.
    그래서 이 규칙의 `when`이 실제로 본 플래그만 질의에 쓴다. 제목은 세 번 반복해 가중한다.
    """
    scope = event.scope
    flag_words = [
        FLAG_WORDS[flag]
        for flag in dict.fromkeys([*rule.when.flags_any, *rule.when.flags_all])
        if flag in FLAG_WORDS
    ]
    parts = [
        rule.title,
        rule.title,
        rule.title,
        rule.domain,
        rule.axis,
        KIND_WORDS.get(scope.kind, ""),
        STAGE_WORDS.get(scope.stage, ""),
        *flag_words,
    ]
    if index == INDEX_ORG:
        parts.append("소관 담당부서 협의 확인")
    return " ".join(part for part in parts if part)


def _to_citation(hit: Hit, query: str, index: str) -> Citation:
    chunk = hit.chunk
    return Citation(
        chunk_id=chunk.chunk_id,
        doc_id=chunk.doc_id,
        doc_title=chunk.doc_title,
        url=chunk.url,
        article=chunk.article,
        article_title=chunk.article_title,
        dept=chunk.dept,
        quote=chunk.quote(),
        score=round(hit.score, 3),
        query=query,
        index=index,
    )


def _default_root() -> Path:
    from .collect import repo_root

    return repo_root()


def search(
    query: str,
    *,
    root: Path | None = None,
    index: str = INDEX_REGULATIONS,
    k: int = 3,
    min_score: float = 1.0,
) -> list[Citation]:
    """도구·CLI가 부르는 검색. 규정 조항(`regulations`) 또는 부서 소관(`org`)."""
    hits = get_index(index, root or _default_root()).search(query, k=k, min_score=min_score)
    return [_to_citation(hit, query, index) for hit in hits]


def _diverse(citations: list[Citation], k: int) -> list[Citation]:
    """같은 부서 조항이 상한을 다 쓰지 않도록 서로 다른 소관 부서 순으로 고른다."""
    picked: list[Citation] = []
    seen: set[str] = set()
    for citation in citations:
        key = citation.dept or citation.chunk_id
        if key in seen:
            continue
        seen.add(key)
        picked.append(citation)
        if len(picked) >= k:
            break
    return picked


def retrieve(
    rule: Rule,
    event: Event,
    *,
    root: Path | None = None,
    top_k: int = 2,
    min_score: float = 32.0,
) -> list[Citation]:
    """룰셋이 잡은 체크 항목 하나에 대한 인용 — 규정 조항 먼저, 조직도 소관 다음.

    `top_k`는 규정 조항 수, 조직도는 소관 부서가 겹치지 않도록 최대 `top_k + 1`건.
    같은 조항이 두 색인에서 나오면 한 번만 남긴다.
    """
    regulations = search(
        build_query(rule, event, INDEX_REGULATIONS),
        root=root,
        index=INDEX_REGULATIONS,
        k=top_k,
        min_score=min_score,
    )
    org_hits = search(
        build_query(rule, event, INDEX_ORG),
        root=root,
        index=INDEX_ORG,
        k=top_k * 3,
        min_score=min_score * 0.4,  # 조직도 문장은 짧아 점수가 낮게 나온다
    )
    citations: list[Citation] = []
    seen: set[str] = set()
    for citation in [*regulations, *_diverse(org_hits, top_k + 1)]:
        if citation.chunk_id in seen:
            continue
        seen.add(citation.chunk_id)
        citations.append(citation)
    return citations[: top_k + 2]  # 카드 한 장에 붙는 인용 상한
