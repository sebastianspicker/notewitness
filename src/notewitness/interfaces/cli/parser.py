"""Argument parser registration for local processing commands."""

from __future__ import annotations

import argparse

from notewitness.core.analysis.analysis import AnalysisStage
from notewitness.core.transcription.options import (
    DisfluencyPolicy,
    TranscriptExportFormat,
)
from notewitness.lessons.music_export import MusicExportFormat


# Continuous pitch is left out: its dense output fills the project file.
AUTOMATIC_ANALYSIS_STAGES = (
    AnalysisStage.ACTIVITY_SEGMENTATION,
    AnalysisStage.ANONYMOUS_DIARIZATION,
    AnalysisStage.NOTE_TRANSCRIPTION,
    AnalysisStage.INSTRUMENT_DETECTION,
)
ANALYSIS_STAGE_CHOICES = (
    *AUTOMATIC_ANALYSIS_STAGES,
    AnalysisStage.CONTINUOUS_PITCH,
    AnalysisStage.INSTRUMENT_DIARIZATION,
    AnalysisStage.SCORE_ALIGNMENT,
)
OPERATIONAL_COMMANDS = frozenset(
    {
        "add-actor",
        "analysis-job",
        "analyze-local",
        "export-music",
        "ingest-media",
        "integrate-run",
        "review-accept",
        "runtime-doctor",
        "transcribe-local",
    }
)


def register_operational_commands(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
) -> None:
    """Register local workflows without hiding required operator decisions."""

    ingest = subparsers.add_parser(
        "ingest-media",
        help="copy and checksum one local media file into a private project",
    )
    ingest.add_argument("project", help="Project directory or its project.json.")
    ingest.add_argument("media", help="Local audio or video file to copy into the project.")
    ingest_rights = ingest.add_mutually_exclusive_group(required=True)
    ingest_rights.add_argument("--rights-id", help="Existing rights record that covers this file.")
    ingest_rights.add_argument(
        "--create-restricted-rights", action="store_true",
        help="Create a new restricted rights record for this file.",
    )
    ingest.add_argument("--ffprobe-path", help="Path to ffprobe, if it is not found automatically.")

    transcribe = subparsers.add_parser(
        "transcribe-local",
        help="run an explicit local Whisper checkpoint with network denied",
    )
    transcribe.add_argument("project", help="Project directory or its project.json.")
    transcribe.add_argument("source_id", help="ID of the media source, as printed by ingest-media.")
    transcribe.add_argument("--model-checkpoint", required=True, help="Local Whisper model file.")
    transcribe.add_argument("--model-license", required=True, help="License of the model file.")
    transcribe.add_argument(
        "--adapter-license", required=True,
        help="License of the Whisper program.",
    )
    transcribe.add_argument("--ffmpeg-license", required=True, help="License of your ffmpeg build.")
    transcribe.add_argument(
        "--whisper-path",
        help="Path to the Whisper program, if it is not found automatically.",
    )
    transcribe.add_argument(
        "--ffprobe-path",
        help="Path to ffprobe, if it is not found automatically.",
    )
    transcribe.add_argument(
        "--ffmpeg-path",
        help="Path to ffmpeg, if it is not found automatically.",
    )
    transcribe.add_argument("--language", help="Language of the recording; detected if left out.")
    transcribe.add_argument("--beam-size", type=int, default=5, help="Whisper beam size.")
    transcribe.add_argument(
        "--threads", type=int, default=0,
        help="Number of CPU threads; 0 lets Whisper choose.",
    )
    transcribe.add_argument(
        "--device", choices=("cpu", "cuda", "mps"), default="cpu",
        help="Processor that runs the model.",
    )
    transcribe.add_argument(
        "--timeout-seconds", type=int, default=7_200,
        help="Stop the run after this many seconds.",
    )
    transcribe.add_argument(
        "--disfluencies",
        choices=tuple(policy.value for policy in DisfluencyPolicy),
        default=DisfluencyPolicy.INCLUDE.value,
        help="Keep or remove hesitations and repeats.",
    )
    transcribe.add_argument(
        "--pause-ms", type=int, choices=(0, 1_000, 2_000, 3_000), default=0,
        help="Mark pauses of at least this many milliseconds; 0 turns this off.",
    )
    transcribe.add_argument(
        "--visible-timestamps", action="store_true",
        help="Show timestamps in the exported transcript.",
    )
    transcribe.add_argument(
        "--timestamp-interval-ms", type=int, default=60_000,
        help="Milliseconds between shown timestamps.",
    )
    transcribe.add_argument(
        "--format", choices=tuple(item.value for item in TranscriptExportFormat),
        help="Also export the transcript in this format.",
    )
    transcribe.add_argument(
        "--authorize-local-export", action="store_true",
        help="Confirm that the rights allow this export.",
    )
    transcribe.add_argument(
        "--acknowledge-export-losses", action="store_true",
        help="Confirm that the export format drops some information.",
    )

    integrate = subparsers.add_parser(
        "integrate-run",
        help="recover idempotent graph publication from a completed private run",
    )
    integrate.add_argument("project", help="Project directory or its project.json.")
    integrate.add_argument("run_id", help="ID of a finished run under runs/.")

    analyze = subparsers.add_parser(
        "analyze-local",
        help="run explicit local diarization and music-analysis engines",
    )
    analyze.add_argument("project", help="Project directory or its project.json.")
    analyze.add_argument("source_id", help="ID of the media source, as printed by ingest-media.")
    analyze.add_argument("--analysis-path", required=True, help="Local analysis program to run.")
    analyze.add_argument(
        "--ffmpeg-path",
        help="Path to ffmpeg, if the analysis program needs it to read compressed recordings.",
    )
    analyze.add_argument(
        "--adapter-version", required=True,
        help="Version of the analysis program.",
    )
    analyze.add_argument(
        "--adapter-license", required=True,
        help="License of the analysis program.",
    )
    analyze.add_argument("--model-path", required=True, help="Local model file or directory.")
    analyze.add_argument("--model-license", required=True, help="License of the model.")
    analyze.add_argument(
        "--stage", action="append", choices=tuple(stage.value for stage in ANALYSIS_STAGE_CHOICES), dest="stages",
        help="Stage to run; repeat for more. continuous_pitch runs only when named, because its dense output fills the project file.",
    )
    analyze.add_argument(
        "--start-us", type=int, default=0,
        help="Start of the span to analyse, in microseconds.",
    )
    analyze.add_argument(
        "--duration-us", type=int, required=True,
        help="Length of the span in microseconds; see metadata.duration_us in the ingest-media output.",
    )
    analyze.add_argument(
        "--diarization-mode", choices=("off", "auto", "exact"), default="auto",
        help="How to separate speakers.",
    )
    analyze.add_argument(
        "--exact-speaker-count", type=int,
        help="Number of speakers for exact mode.",
    )
    analyze.add_argument(
        "--detect-overlap", action="store_true",
        help="Ask for overlapping speech.",
    )
    analyze.add_argument("--score-path", help="Local score file for score alignment.")
    analyze.add_argument("--score-id", help="ID to record for the score.")
    analyze.add_argument("--score-license", help="License of the score.")
    analyze.add_argument(
        "--stage-parameters", metavar="FILE",
        help="JSON file mapping stage names to their parameter objects.",
    )
    analyze.add_argument(
        "--timeout-seconds", type=int, default=3_600,
        help="Stop a stage after this many seconds.",
    )
    analysis_mode = analyze.add_mutually_exclusive_group()
    analysis_mode.add_argument(
        "--one-shot", action="store_true",
        help="Run once without a resumable job.",
    )
    analysis_mode.add_argument(
        "--enqueue-only", action="store_true",
        help="Create the job without running it.",
    )
    analysis_mode.add_argument(
        "--resume", action="store_true",
        help="Continue the job named with --job-id, using the same options.",
    )
    analyze.add_argument("--job-id", help="Name of the job; generated if left out.")
    analyze.add_argument("--worker-id", help="Name of this worker; generated if left out.")
    analyze.add_argument(
        "--lease-seconds", type=float, default=120.0,
        help="How long the job stays reserved without a sign of life.",
    )

    music_export = subparsers.add_parser(
        "export-music", help="export accepted notes to a private CSV or MIDI file"
    )
    music_export.add_argument("project", help="Project directory or its project.json.")
    music_export.add_argument(
        "--format", choices=tuple(item.value for item in MusicExportFormat), required=True,
        help="File format to write.",
    )
    music_export.add_argument(
        "--filename", required=True,
        help="Name of the new file under exports/.",
    )
    music_export.add_argument("--source-id", help="Export only notes from this media source.")
    music_export.add_argument(
        "--include-suggestions", action="store_true",
        help="Also export notes nobody has reviewed yet, marked as unreviewed.",
    )
    music_export.add_argument(
        "--authorize-local-export", action="store_true",
        help="Confirm that the rights allow this export.",
    )
    music_export.add_argument(
        "--acknowledge-export-losses", action="store_true",
        help="Confirm that the export format drops some information.",
    )

    analysis_job = subparsers.add_parser(
        "analysis-job", help="inspect, cancel, or recover a durable local analysis job"
    )
    analysis_job.add_argument("project", help="Project directory or its project.json.")
    analysis_job.add_argument(
        "job_id", nargs="?",
        help="Job to show; all jobs are listed if left out.",
    )
    analysis_job_action = analysis_job.add_mutually_exclusive_group()
    analysis_job_action.add_argument("--cancel", action="store_true", help="Cancel the named job.")
    analysis_job_action.add_argument(
        "--recover-stale", action="store_true",
        help="Release jobs whose worker stopped and whose lease has ended.",
    )

    actor = subparsers.add_parser(
        "add-actor", help="add a project-local human actor for transcript review"
    )
    actor.add_argument("project")
    actor.add_argument("--actor-id", required=True)
    actor.add_argument("--role", required=True)
    actor.add_argument("--visibility", choices=("restricted", "project", "public"), default="restricted")
    actor.add_argument("--instrument-role")

    review = subparsers.add_parser(
        "review-accept", help="append human acceptance without replacing machine suggestions"
    )
    review.add_argument("project")
    review.add_argument("--event", action="append", required=True, dest="event_ids")
    review.add_argument("--author", required=True)
    review.add_argument("--reason", required=True)
    review.add_argument("--replacement-text")
    review.add_argument("--speaker")

    doctor = subparsers.add_parser(
        "runtime-doctor", help="probe local prototype prerequisites without running a model"
    )
    doctor.add_argument("--model-checkpoint")
    doctor.add_argument("--model-license")
    doctor.add_argument("--adapter-license")
    doctor.add_argument("--ffmpeg-license")
    doctor.add_argument("--whisper-path")
    doctor.add_argument("--ffprobe-path")
    doctor.add_argument("--ffmpeg-path")
