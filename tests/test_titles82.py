"""Decision 82: titles that name the same song differently, and compilations."""
from needlestack.identifier.records import fits, which
from needlestack.identifier.titles import hit


def test_a_bracketed_other_name_answers_for_the_song():
    assert hit("O Holy Night", "Cantique Noël (O Holy Night)") == 2
    assert hit("Cantique Noël", "Cantique Noël (O Holy Night)") == 2


def test_a_version_note_in_brackets_is_not_another_name():
    assert hit("Live at Leeds", "Summertime Blues (Live at Leeds)") == 0
    assert hit("Gui Borrato Remix", "Black River (Gui Borrato Remix)") == 0
    assert hit("Paul Conboy", "Old John (feat. Paul Conboy)") == 0


def test_a_catalogue_number_is_not_part_of_the_title():
    assert hit("Panis Angelicus, Op. 12/v", "Panis Angelicus") == 2
    assert hit("Ave Maria, D. 839 (Arr. Gamley)", "Ave Maria") == 2
    assert hit("Symphony No. 5", "Symphony No. 9") == 0                 # numbers that aren't catalogue numbers count


def test_a_movement_answers_for_the_work_it_is_from():
    assert hit("Le sette ultime parole di nostro Signore sulla croce: Qual Ciglio Candido",
               "Qual'ciglio Candido (Parola Quinta)") >= 1
    assert hit("Act 1: Intro", "Intro") == 0                               # too short to be told apart


OST = {"id": "va:1", "artist": "Various Artists", "title": "The Crow",
       "tracks": [{"n": "A1", "title": "Burn"}, {"n": "A2", "title": "Golgotha Tenement Blues"},
                  {"n": "A3", "title": "Big Empty"}, {"n": "B1", "title": "Dead Souls"}]}
JD = {"id": "jd:1", "artist": "Joy Division", "title": "Still", "tracks": [{"n": "A1", "title": "Dead Souls"}]}


def test_a_soundtrack_s_songs_find_the_various_artists_record():
    rec, pos = which([OST, JD], "Machines of Loving Grace", ["Golgotha Tenement Blues", "Big Empty"])
    assert rec is OST and pos == [1, 2]


def test_a_compilation_never_takes_a_song_from_the_artist_s_own_record():
    assert list(fits([OST, JD], "Joy Division", ["Dead Souls"])) == ["jd:1"]
    assert list(fits([OST, JD], "Nine Inch Nails", ["Dead Souls"])) == ["va:1"]
