"""Cost estimate endpoints under /api/v1/cost (F-CST-01 .. F-CST-04).

`GET /cost/pricing` is public; the estimates need a signed-in user but call no model, so they
are not rate limited as model calls. An unknown model is 422, never a zero estimate.
"""

from fastapi import APIRouter, Depends

from retrivex.auth.deps import current_user
from retrivex.cost import estimate
from retrivex.cost.pricing import PRICES_AS_OF, PRICES_VERIFIED, pricing_catalogue
from retrivex.schemas.cost import (
    CompareOut,
    CompareRequest,
    CompareResultOut,
    IngestionOut,
    IngestionRequest,
    PricingOut,
    QueryOut,
    QueryRequest,
)

router = APIRouter(prefix="/cost", tags=["cost"])
AUTH = [Depends(current_user)]
FIRST_MONTH_QUERIES = 1_000


def _ingestion_out(result: estimate.IngestionEstimate) -> IngestionOut:
    return IngestionOut.model_validate(result)


def _query_out(result: estimate.QueryEstimate) -> QueryOut:
    return QueryOut.model_validate(result)


@router.get("/pricing", response_model=PricingOut)
async def pricing() -> PricingOut:
    """The embedding and LLM price tables and the rerank price, dated and marked unverified."""
    return PricingOut.model_validate(pricing_catalogue())


@router.post("/estimate-ingestion", response_model=IngestionOut, dependencies=AUTH)
async def estimate_ingestion(body: IngestionRequest) -> IngestionOut:
    return _ingestion_out(
        estimate.ingestion(
            body.doc_char_count,
            body.chunk_size,
            body.overlap,
            body.embedding_model,
            body.contextual_chunking,
            body.llm_model,
        )
    )


@router.post("/estimate-query", response_model=QueryOut, dependencies=AUTH)
async def estimate_query(body: QueryRequest) -> QueryOut:
    return _query_out(
        estimate.query(
            body.top_k,
            body.avg_chunk_tokens,
            body.embedding_model,
            body.rerank,
            body.augmentation,
            body.llm_model,
            body.queries_per_month,
            body.generate,
        )
    )


@router.post("/compare", response_model=CompareOut, dependencies=AUTH)
async def compare(body: CompareRequest) -> CompareOut:
    """One result per config, in input order. An empty list or more than 20 configs is 422."""
    results = estimate.compare(body.doc_char_count, [cfg.model_dump() for cfg in body.configs])
    return CompareOut(
        results=[
            CompareResultOut(
                index=r.index,
                config=r.config,
                ingestion=_ingestion_out(r.ingestion),
                query=_query_out(r.query),
                first_month_total=round(
                    r.ingestion.total_ingestion_cost
                    + r.query.per_query_cost
                    * (r.config["queries_per_month"] or FIRST_MONTH_QUERIES),
                    6,
                ),
            )
            for r in results
        ],
        prices_as_of=PRICES_AS_OF,
        prices_verified=PRICES_VERIFIED,
    )
