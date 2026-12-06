"""Context snippets of heading and passage cards: pieces of one word are joined without spaces.

A producer (Chrome's printing, for one) may put each letter, or each kerned piece of a word, in its own text object, and
PDF Remediator's own tagging gives each its own marked-content item. Joined with a space each, a heading read
"S e p t e m b e r" and "Maple S tr eet". The page's own geometry says where the spaces are.
"""
import pikepdf

from pdf_remediator import sidecar
from pdf_remediator.sidecar import Snippet, join_snippets


def piece(text, left, right, bottom=0.0, top=9.0, *, space_before=False, space_after=False):
    return Snippet(text, ((left, bottom, right, top), not space_before), ((left, bottom, right, top), not space_after))


def test_letters_and_kerned_pieces_of_one_word_join_without_spaces():
    parts = [piece("Maple S", 0, 60), piece("tr", 60.8, 70), piece("eet", 70.9, 90),
             piece("Book", 95, 125), piece("Club", 129.5, 160)]
    assert join_snippets(parts) == "Maple Street Book Club"


def test_letters_of_different_heights_and_an_apostrophe_stay_in_their_word():
    parts = [piece("m", 0, 8, top=6.5), piece("b", 8.9, 14), piece("e", 14.8, 20, top=6.5), piece("r", 20.6, 24, top=6.5),
             piece("'", 24.5, 25.5, bottom=6.5, top=9.0), piece("s", 26, 30, top=6.5)]
    assert join_snippets(parts) == "mber's"


def test_a_gap_a_new_line_or_a_spoken_space_keeps_the_space():
    assert join_snippets([piece("Before", 0, 40), piece("each", 45, 70)]) == "Before each"
    assert join_snippets([piece("first", 0, 30), piece("line", 0, 25, bottom=-14, top=-5)]) == "first line"
    assert join_snippets([piece("Before", 0, 40, space_after=True), piece("each", 40.5, 70)]) == "Before each"


def test_plain_strings_without_positions_are_joined_as_before():
    assert join_snippets(["One", "two"]) == "One two"


def test_a_heading_printed_letter_by_letter_reads_as_words(tmp_path):
    path = tmp_path / "letters.pdf"
    with pikepdf.new() as pdf:
        page = pdf.add_blank_page(page_size=(300, 200))
        font = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1, BaseFont=pikepdf.Name.Helvetica))
        page.obj.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font))
        content, x, mcid = b"", 20.0, 0
        widths = {"O": 0.778, "c": 0.5, "t": 0.278, "o": 0.556, "b": 0.556, "e": 0.556, "r": 0.333, " ": 0.278}
        for char in "October tour":
            if char != " ":
                content += f"/Span <</MCID {mcid}>> BDC BT /F1 14 Tf {x:.3f} 100 Td ({char}) Tj ET EMC\n".encode()
                mcid += 1
            x += widths.get(char, 0.556) * 14
        page.obj.Contents = pdf.make_stream(content)
        pdf.save(path)
    contexts = sidecar._marked_text_contexts(path)
    assert join_snippets([contexts[(1, n)] for n in range(mcid)]) == "October tour"
