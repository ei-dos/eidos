"""Pure Moonphase HTTP presentation; no storage access or authorization."""
from __future__ import annotations

from eidos.api.dependencies import snapshot_response_fields
from eidos.api.schemas import (
    CellSummary,
    ExpressionCellResponse,
    ExpressionCurrentResponse,
    ExpressionJourneyFrameResponse,
    ExpressionJourneyResponse,
    JourneyCellValue,
    JourneyFrameResponse,
    MoonphaseJourneyResponse,
    VisibleEgoProfile,
    VisibleExpressionCurrentResponse,
)
from eidos.application.expression_current import ExpressionCell, ExpressionCurrent, ExpressionJourney
from eidos.application.journey_timeline import JourneyTimeline
from eidos.moonphase import Snapshot
from eidos.moonphase.geometry import APPROVED_GEOMETRY_VERSION
from eidos.moonphase.profiles import ordered_profiles
from eidos.pdm.catalog_matching import MULTILINGUAL_SIMILARITY_CROSSWALK_VERSION
from eidos.pdm.meaning_catalog import APPROVED_MAP_VERSION


def supports_approved_geometry(snapshot: Snapshot) -> bool:
    return (snapshot.map_version == APPROVED_MAP_VERSION
            and snapshot.geometry_version == APPROVED_GEOMETRY_VERSION)


def supports_expression(snapshot: Snapshot) -> bool:
    return (supports_approved_geometry(snapshot)
            and snapshot.crosswalk_version == MULTILINGUAL_SIMILARITY_CROSSWALK_VERSION)


def _expression_cells(cells: tuple[ExpressionCell, ...]) -> tuple[ExpressionCellResponse, ...]:
    return tuple(ExpressionCellResponse(
        meaning_id=cell.meaning_id,
        active_count=cell.active_count,
        brightness=cell.brightness,
        evidence_count=cell.evidence_count,
    ) for cell in cells)


def expression_current_response(result: ExpressionCurrent) -> ExpressionCurrentResponse:
    return ExpressionCurrentResponse(
        layout_version=result.layout_version,
        current=_expression_cells(result.current),
        unknown_time_evidence_count=result.unknown_time_evidence_count,
    )


def visible_current_response(
    snapshot: Snapshot,
    selection_generation: int,
    expression: ExpressionCurrentResponse | None,
) -> VisibleExpressionCurrentResponse:
    profile_states = (
        ordered_profiles(snapshot)
        if supports_approved_geometry(snapshot)
        else ()
    )
    fields = snapshot_response_fields(snapshot)
    cells = fields["cell_states"]
    cells_by_axis: dict[str, list[CellSummary]] = {}
    if profile_states:
        for cell in cells:
            cells_by_axis.setdefault(cell.slot_id.split("/")[1], []).append(cell)
    return VisibleExpressionCurrentResponse(
        selection_generation=selection_generation,
        **fields,
        profiles=tuple(VisibleEgoProfile(
            axis_id=state.profile.axis_id,
            name=state.profile.name,
            animal=state.profile.animal,
            perspective=state.profile.perspective,
            tone=state.profile.tone,
            expansion_topic=state.profile.expansion_topic,
            active=state.active,
            status="observed" if state.active else "unobserved",
            active_cell_count=state.active_cell_count,
            observation_count=state.observation_count,
            cell_states=tuple(cells_by_axis.get(state.profile.axis_id, ())),
        ) for state in profile_states),
        expression=expression,
    )


def journey_response(
    snapshot: Snapshot,
    selection_generation: int,
    timeline: JourneyTimeline,
    expression_result: ExpressionJourney | None,
) -> MoonphaseJourneyResponse:
    has_frames = bool(timeline.frames)
    return MoonphaseJourneyResponse(
        status="ready" if has_frames else "no_data",
        selection_generation=selection_generation,
        start_utc=snapshot.start_utc,
        end_utc=snapshot.end_utc,
        unknown_time_observation_count=max(
            snapshot.unknown_time_observation_count, timeline.unknown_time_count,
        ),
        frames=tuple(JourneyFrameResponse(
            source_time_utc=frame.source_time_utc,
            active_cell_count=frame.active_cell_count,
            cells=tuple(JourneyCellValue(slot_id=slot_id, brightness=brightness)
                        for slot_id, brightness in frame.cell_values),
        ) for frame in timeline.frames),
        expression=(ExpressionJourneyResponse(
            layout_version=expression_result.layout_version,
            frames=tuple(ExpressionJourneyFrameResponse(
                source_time_utc=frame.source_time_utc,
                current=_expression_cells(frame.current),
                final=frame.final,
            ) for frame in expression_result.frames),
            unknown_time_evidence_count=expression_result.unknown_time_evidence_count,
        ) if expression_result is not None else None),
    )
