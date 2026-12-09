# nl2sql.py
# Clean Architecture: Use Case Layer
# Natural language -> SQL, with verification and repair of the generated query.
#
#   1. The generator proposes its best candidate; only if the analyzer rejects it are further
#      candidates generated (keeps the common case fast on CPU).
#   2. Each candidate is checked by the analyzer against the schema; the first valid one wins.
#   3. If none is valid, the top candidate is passed to the repair engine and the repaired
#      query is re-verified.

from typing import Any, Callable, Dict, Optional

from analysis.schema import DatabaseSchema
from models.domain.interfaces import ISQLGenerator
from .diagnosis import DiagnosisService


class GenerationCancelled(Exception):
    """Raised when the caller asks a long generation to stop (job cancel/deadline)."""


class NL2SQLService:
    def __init__(self, generator: ISQLGenerator, diagnosis: DiagnosisService, num_candidates: int = 3):
        self.generator = generator
        self.diagnosis = diagnosis
        self.num_candidates = num_candidates

    def run(
        self,
        question: str,
        schema: DatabaseSchema,
        num_candidates: Optional[int] = None,
        should_stop: Optional[Callable[[], bool]] = None,
    ) -> Dict[str, Any]:
        k = num_candidates or self.num_candidates
        stop = should_stop or (lambda: False)
        gen = self.generator.generate(question, schema, 1)
        pool = list(gen["candidates"])
        elapsed = gen["inference_time_ms"]
        checked, analyses = self._check(pool, schema)
        if k > 1 and not any(c["error_class"] == "CORRECT" for c in checked):
            if stop():
                raise GenerationCancelled("cancelled between candidates")
            more = self.generator.generate(question, schema, k)
            elapsed += more["inference_time_ms"]
            known = {c["sql"].lower() for c in pool}
            pool += [c for c in more["candidates"] if c["sql"].lower() not in known][: k - len(pool)]
            checked, analyses = self._check(pool, schema)

        chosen = next((c for c in checked if c["error_class"] == "CORRECT"), None)
        repair = None
        if chosen is not None:
            final_sql, status = chosen["sql"], ("valid" if chosen["rank"] == 1 else "valid_alternative")
        elif checked:
            if stop():
                raise GenerationCancelled("cancelled before repair")
            repair = self.diagnosis.repair(checked[0]["sql"], schema, analyses[0] if analyses else None)
            final_sql = repair.repaired_query if repair.success else checked[0]["sql"]
            status = "repaired" if repair.success else "invalid"
        else:
            final_sql, status = None, "no_candidate"

        if stop():
            raise GenerationCancelled("cancelled before diagnosis")
        diagnosis = self.diagnosis.diagnose(final_sql, schema) if final_sql else None
        return {
            "question": question,
            "sql": final_sql,
            "status": status,
            "candidates": checked,
            "repair": repair.to_dict() if repair else None,
            "diagnosis": diagnosis.to_dict() if diagnosis else None,
            "generator": gen["model"],
            "prompt_truncated": gen["prompt_truncated"],
            "generation_time_ms": elapsed,
        }

    def _check(self, candidates, schema):
        """Analyses every candidate. Returns the summaries and the analyses (kept apart so the
        analyses do not end up in the JSON response)."""
        out = []
        analyses = []
        for rank, cand in enumerate(candidates):
            analysis = self.diagnosis.analyzer.analyze(cand["sql"], schema)
            analyses.append(analysis)
            out.append(
                {
                    **cand,
                    "rank": rank + 1,
                    "error_class": analysis.error_class,
                    "issues": [i.message for i in analysis.issues],
                }
            )
        return out, analyses
