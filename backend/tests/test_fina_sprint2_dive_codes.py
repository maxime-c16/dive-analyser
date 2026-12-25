"""Parsing dive codes from captions."""

from app.services.dive_code_parser import DiveCodeParser, DiveCodeData



class TestDiveCodeParser:
    """Test the DiveCodeParser service"""

    def test_parse_minimal_app_format(self):
        """Parse minimal app format: just dive code"""
        result = DiveCodeParser.parse("101B")
        assert result.is_valid
        assert result.dive_code == "101B"
        assert result.group == 1
        assert result.direction == 1
        assert result.position == "B"
        assert result.height == "1m"
        assert not result.is_sync
        assert not result.is_smack

    def test_parse_full_app_format_with_perf_and_height(self):
        """Parse app format with performance and height"""
        result = DiveCodeParser.parse("101B M 3m")
        assert result.is_valid
        assert result.dive_code == "101B"
        assert result.performance == "M"
        assert result.performance_numeric == 2
        assert result.height == "3m"
        assert result.platform_type == "springboard"

    def test_parse_app_format_with_sync_flag(self):
        """Parse app format with SYNC flag"""
        result = DiveCodeParser.parse("5231D G 10m SYNC")
        assert result.is_valid
        assert result.dive_code == "5231D"
        assert result.group == 5
        assert result.direction == 2
        assert result.position == "D"
        assert result.performance == "G"
        assert result.performance_numeric == 3
        assert result.height == "10m"
        assert result.is_sync

    def test_parse_app_format_with_smack_flag(self):
        """Parse app format with SMACK flag"""
        result = DiveCodeParser.parse("101C B 1m SMACK")
        assert result.is_valid
        assert result.is_smack

    def test_parse_with_both_sync_and_smack(self):
        """Parse with both SYNC and SMACK flags"""
        result = DiveCodeParser.parse("5231D P 10m SYNC SMACK")
        assert result.is_valid
        assert result.is_sync
        assert result.is_smack

    def test_parse_performance_scale(self):
        """Test all performance ratings"""
        perf_map = {"F": 0, "B": 1, "M": 2, "G": 3, "P": 4}
        for letter, numeric in perf_map.items():
            result = DiveCodeParser.parse(f"101B {letter}")
            assert result.performance == letter
            assert result.performance_numeric == numeric

    def test_parse_height_normalization(self):
        """Test height normalization (7m → 7.5m)"""
        result = DiveCodeParser.parse("101B 7m")
        assert result.is_valid
        assert result.height == "7.5m"  # Normalized

    def test_parse_all_valid_heights(self):
        """Test parsing all valid heights"""
        valid_heights = ["1m", "3m", "5m", "7m", "10m"]
        for height in valid_heights:
            result = DiveCodeParser.parse(f"101B {height}")
            assert result.is_valid, f"Should parse height {height}"

    def test_parse_height_to_platform_mapping(self):
        """Test height to platform type mapping"""
        springboard_heights = {"1m": "springboard", "3m": "springboard"}
        platform_heights = {"5m": "platform", "7.5m": "platform", "10m": "platform"}

        for height, expected_platform in {**springboard_heights, **platform_heights}.items():
            # For 7m test, need to use normalized form
            input_height = "7m" if height == "7.5m" else height
            result = DiveCodeParser.parse(f"101B {input_height}")
            assert result.platform_type == expected_platform

    def test_parse_case_insensitive(self):
        """Test case insensitive parsing"""
        result1 = DiveCodeParser.parse("101b m 3m sync")
        result2 = DiveCodeParser.parse("101B M 3M SYNC")
        assert result1.dive_code == result2.dive_code
        assert result1.performance == result2.performance
        assert result1.is_sync == result2.is_sync

    def test_parse_group_5_twisting_dive(self):
        """Parse group 5 twisting dive"""
        result = DiveCodeParser.parse("5231D")
        assert result.is_valid
        assert result.group == 5
        assert result.direction == 2  # Back (group 5)

    def test_parse_group_6_armstand_dive(self):
        """Parse group 6 armstand dive"""
        result = DiveCodeParser.parse("6031B")
        assert result.is_valid
        assert result.group == 6
        assert result.direction == 0  # Armstand direction

    def test_parse_invalid_empty_input(self):
        """Parse fails on empty input"""
        result = DiveCodeParser.parse("")
        assert not result.is_valid
        assert result.error is not None

    def test_parse_invalid_none_input(self):
        """Parse fails on None input"""
        result = DiveCodeParser.parse(None)
        assert not result.is_valid

    def test_parse_invalid_dive_code_too_short(self):
        """Parse fails on dive code too short"""
        result = DiveCodeParser.parse("101")
        assert not result.is_valid
        assert "4-5 characters" in result.error

    def test_parse_invalid_position_letter(self):
        """Parse fails on invalid position"""
        result = DiveCodeParser.parse("101E")
        assert not result.is_valid
        assert "Position must be A-D" in result.error

    def test_parse_invalid_group_number(self):
        """Parse fails on invalid group (0 or 7+)"""
        result = DiveCodeParser.parse("001B")
        assert not result.is_valid
        assert "1-6" in result.error

    def test_parse_invalid_group_5_direction(self):
        """Parse fails on invalid group 5 direction (must be 1-4)"""
        result = DiveCodeParser.parse("5501B")
        assert not result.is_valid
        assert "1-4" in result.error

    def test_parse_invalid_height(self):
        """Parse invalid height is accepted but recorded"""
        result = DiveCodeParser.parse("101B 2m")
        assert result.is_valid  # Parser is lenient
        assert result.height == "1m"  # Falls back to default

    def test_parse_to_dict(self):
        """Test conversion to dictionary"""
        result = DiveCodeParser.parse("101B M 3m")
        data_dict = DiveCodeParser.to_dict(result)
        assert isinstance(data_dict, dict)
        assert data_dict["dive_code"] == "101B"
        assert data_dict["performance"] == "M"


class TestEdgeCases:
    """Test edge cases and error conditions"""

    def test_very_long_input(self):
        """Handle very long input gracefully"""
        long_input = "101B" + "A" * 1000
        result = DiveCodeParser.parse(long_input)
        assert not result.is_valid  # Should fail

    def test_unicode_input(self):
        """Handle unicode input gracefully"""
        result = DiveCodeParser.parse("🏊 101B")
        # Should fail or handle gracefully
        assert isinstance(result, DiveCodeData)

    def test_numeric_performance_input(self):
        """Don't accept numeric performance (only letters)"""
        result = DiveCodeParser.parse("101B 2")
        # Should parse but '2' won't be recognized as performance
        assert result.performance is None

    def test_whitespace_handling(self):
        """Handle various whitespace"""
        result1 = DiveCodeParser.parse("  101B  ")
        result2 = DiveCodeParser.parse("101B")
        assert result1.dive_code == result2.dive_code

    def test_duplicate_flags(self):
        """Handle duplicate flags"""
        result = DiveCodeParser.parse("101B SYNC SYNC")
        assert result.is_sync
        assert result.is_valid

    def test_group_5_validation_constraints(self):
        """Test group 5 (twisting) specific constraints"""
        # Valid group 5 direction (1-4)
        result = DiveCodeParser.parse("5131D")
        assert result.is_valid
        assert result.group == 5
        assert result.direction == 1

    def test_group_6_armstand_direction(self):
        """Test group 6 (armstand) has direction 0"""
        result = DiveCodeParser.parse("6031B")
        assert result.is_valid
        assert result.group == 6
        assert result.direction == 0
