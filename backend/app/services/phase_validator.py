"""
Validation service for two-phase dive scoring.

Validates phase1/phase2 combinations and converts to legacy single scores
for backwards compatibility with existing analytics.
"""

from typing import Tuple, Optional

from app.services.performance_scoring import composite_grade


class PhaseValidator:
    """Validates two-phase dive scores and handles conversions"""

    # Valid performance levels
    VALID_SCORES = {'F': 0, 'B': 1, 'M': 2, 'G': 3, 'P': 4}

    @staticmethod
    def validate_combination(
        phase1: Optional[str],
        phase2: Optional[str]
    ) -> Tuple[bool, Optional[str]]:
        """
        Validate that phase1/phase2 combination is reasonable.

        Rules:
        - Both must be valid performance letters (F, B, M, G, P)
        - Can be identical (e.g., G/G, M/M)
        - Any combination of valid scores is allowed (coaching will handle it)

        Args:
            phase1: Phase 1 (Hurdle + Flight) score
            phase2: Phase 2 (Opening + Entry) score

        Returns:
            Tuple of (is_valid: bool, error_reason: Optional[str])

        Examples:
            >>> validate_combination("G", "P")
            (True, None)
            >>> validate_combination("F", "G")
            (True, None)
            >>> validate_combination("X", "G")
            (False, "Invalid phase1 score: X")
            >>> validate_combination("G", None)
            (False, "Both phase1 and phase2 must be provided together")
        """
        # Both must be provided or both must be None
        if (phase1 is None) != (phase2 is None):
            return False, "Both phase1 and phase2 must be provided together"

        # If both None, that's OK (legacy format)
        if phase1 is None and phase2 is None:
            return True, None

        # Validate each is a valid performance score
        if phase1 not in PhaseValidator.VALID_SCORES:
            return False, f"Invalid phase1 score: {phase1} (must be F/B/M/G/P)"

        if phase2 not in PhaseValidator.VALID_SCORES:
            return False, f"Invalid phase2 score: {phase2} (must be F/B/M/G/P)"

        # All combinations are valid (coaching will handle different patterns)
        return True, None

    @staticmethod
    def infer_legacy_score(phase1: str, phase2: str) -> str:
        """
        Stored single letter of a two-phase dive.

        The letter is the nearest band of the weighted 0-10 score
        (performance_scoring.composite_grade), so the letter, the number,
        the colour and the success flag always agree. See docs/SCORING.md.
        It used to be min(phase1, phase2), which showed "G" next to 8.65.

        Examples:
            >>> infer_legacy_score("G", "P")
            "P"  # 0.45*7 + 0.55*10 = 8.65
            >>> infer_legacy_score("P", "M")
            "G"  # 6.975
            >>> infer_legacy_score("F", "F")
            "F"
        """
        scores = PhaseValidator.VALID_SCORES
        if phase1 not in scores:
            raise ValueError(f"Invalid phase1 score: {phase1}")
        if phase2 not in scores:
            raise ValueError(f"Invalid phase2 score: {phase2}")
        return composite_grade(phase1, phase2)
