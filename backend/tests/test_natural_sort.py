"""RED/GREEN tests for natural-sort ordering (rule 4.3 of the work plan).

Pure function tests — no database connection required.
"""

from app.modules.images.repositories import compute_orden_positions, natural_sort_key


class TestNaturalSortKey:
    """natural_sort_key must order embedded integers numerically."""

    def test_single_digit_below_double_digit(self):
        """'2.png' sorts before '10.png' (numeric, not lexicographic)."""
        assert natural_sort_key("2.png") < natural_sort_key("10.png")

    def test_zero_padded(self):
        """'page_002' sorts before 'page_010'."""
        assert natural_sort_key("page_002.png") < natural_sort_key("page_010.png")

    def test_mixed_case_case_insensitive(self):
        """Comparison is case-insensitive for non-digit parts."""
        assert natural_sort_key("Page.png") == natural_sort_key("page.png")

    def test_no_numbers_falls_back_to_name(self):
        """Filenames without digits fall back to case-insensitive name compare."""
        assert natural_sort_key("apple.png") < natural_sort_key("banana.png")

    def test_different_names_have_different_keys(self):
        """Distinct filenames must produce distinct sort keys."""
        assert natural_sort_key("a.png") != natural_sort_key("b.png")

    def test_case_only_differences_are_equal(self):
        """Case-only differences produce equal keys (tie broken by upload order)."""
        assert natural_sort_key("2.png") == natural_sort_key("2.PNG")


class TestComputeOrdenPositions:
    """compute_orden_positions must assign orden 0..N-1 in natural order."""

    def test_sequential_numbers(self):
        items = [("10.png", "t1"), ("2.png", "t2"), ("1.png", "t3")]
        result = compute_orden_positions(items)
        orden_by_name = {nombre: orden for nombre, orden in result}
        assert orden_by_name["1.png"] == 0
        assert orden_by_name["2.png"] == 1
        assert orden_by_name["10.png"] == 2

    def test_starts_at_zero(self):
        items = [("a.png", "t1")]
        result = compute_orden_positions(items)
        assert result == [("a.png", 0)]

    def test_tie_break_by_upload_order(self):
        """Same filename: earlier timestamp gets lower orden."""
        items = [("a.png", "t1"), ("a.png", "t2")]
        result = compute_orden_positions(items)
        assert result[0][1] == 0  # t1 first
        assert result[1][1] == 1  # t2 second

    def test_mixed_case_and_numbers(self):
        items = [
            ("Page_10.png", "t1"),
            ("page_2.png", "t2"),
            ("Page_1.png", "t3"),
        ]
        result = compute_orden_positions(items)
        orden_by_name = {nombre: orden for nombre, orden in result}
        # Case-insensitive: page_1 < page_2 < page_10
        assert orden_by_name["Page_1.png"] == 0
        assert orden_by_name["page_2.png"] == 1
        assert orden_by_name["Page_10.png"] == 2

    def test_returns_consecutive_orden(self):
        items = [("z.png", "t1"), ("a.png", "t2"), ("m.png", "t3")]
        result = compute_orden_positions(items)
        ordens = [orden for _, orden in result]
        assert ordens == [0, 1, 2]
