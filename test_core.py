import os
import random
import statistics
import sys
import time
import unittest
from unittest import mock

import core


class SimilarityTest(unittest.TestCase):
    def test_related_pairs_score_higher(self):
        s = core.similarity
        self.assertGreater(s("강아지 사료", "강아지 간식"), s("강아지 사료", "여름 휴가"))
        self.assertGreater(s("사과", "사과나무"), s("사과", "바나나"))
        self.assertGreater(s("고양이사료", "강아지사료"), s("고양이사료", "주식 투자"))
        self.assertGreater(s("Machine Learning", "machine-learning model"), s("Machine Learning", "pizza"))
        self.assertEqual(s("Python", " python "), 1.0)
        # sharing a name counts as similar even with particles or a different word order
        self.assertGreater(s("모차르트의 레퀴엠", "볼프강 아마데우스 모차르트"), 0.5)
        self.assertGreater(s("베토벤의 교향곡 9번 합창", "루트비히 판 베토벤"), 0.5)
        self.assertGreater(s("로베르트 슈만과 클라라 슈만", "슈만의 피아노 협주곡"), 0.5)
        self.assertLess(s("12사도", "12음 음렬주의"), 0.45)  # sharing only a number stays weak
        self.assertLess(s("아브라함과 이삭 그리고 야곱", "그리고 아무도 없었다"), 0.45)
        self.assertLess(s("바다", "컴퓨터"), 0.2)


class ArrangeTest(unittest.TestCase):
    WORDS = [
        "강아지 사료", "강아지 간식", "강아지 장난감", "강아지 산책",
        "고양이 사료", "고양이 간식", "고양이 모래", "고양이 장난감",
        "여름 휴가", "여름 바다", "여름 축제", "겨울 스키", "겨울 온천",
        "파이썬", "파이썬 기초", "자바스크립트", "리액트", "커피", "녹차", "홍차",
        "피자", "치킨", "떡볶이", "김밥", "라면",
    ]

    def test_is_permutation(self):
        order = core.arrange(self.WORDS, random.Random(1))
        self.assertEqual(sorted(order), sorted(self.WORDS))

    def test_reduces_clustering_vs_shuffle(self):
        rng = random.Random(7)
        shuffled, arranged = [], []
        for _ in range(20):
            w = self.WORDS[:]
            rng.shuffle(w)
            shuffled.append(core.neighbor_cost(w))
            arranged.append(core.neighbor_cost(core.arrange(self.WORDS, rng)))
        print(f"\n  neighbor cost: shuffle={statistics.mean(shuffled):.3f} arranged={statistics.mean(arranged):.3f}")
        self.assertLess(statistics.mean(arranged), statistics.mean(shuffled) * 0.7)

    def test_groups_spread_out(self):
        fields = ["역사", "문학", "미술", "과학", "음악", "철학", "종교"]
        words = [f"주제{i:03d}" for i in range(140)]  # keywords that are nearly identical as text
        groups = {w: fields[i % 7] for i, w in enumerate(words)}
        rng = random.Random(5)

        def same_adjacent(order):
            return sum(groups[order[i]] == groups[order[(i + 1) % len(order)]] for i in range(len(order)))

        shuffled = words[:]
        rng.shuffle(shuffled)
        arranged = core.arrange(words, rng, groups=groups)
        print(f"\n  same-group neighbors: shuffle={same_adjacent(shuffled)} arranged={same_adjacent(arranged)}")
        self.assertEqual(sorted(arranged), sorted(words))
        self.assertLessEqual(same_adjacent(arranged), 2)
        self.assertGreater(len({tuple(core.arrange(words, rng, groups=groups)) for _ in range(5)}), 4)

    def test_still_random(self):
        rng = random.Random()
        orders = {tuple(core.arrange(self.WORDS, rng)) for _ in range(10)}
        self.assertGreater(len(orders), 8)

    def test_small_and_large(self):
        for n in (0, 1, 2, 3, 4, 5):
            self.assertEqual(sorted(core.arrange(list("abcde")[:n])), sorted(list("abcde")[:n]))
        big = [f"키워드{i} 항목{i % 37}" for i in range(3000)]
        t = time.perf_counter()
        order = core.arrange(big)
        dt = time.perf_counter() - t
        print(f"\n  arrange(3000) took {dt:.2f}s")
        self.assertEqual(len(set(order)), 3000)
        self.assertLess(dt, 15)  # only catches a runaway: the real time depends on the PC


class ParseTest(unittest.TestCase):
    def test_decode_cp949(self):
        text, enc = core.decode_bytes("키워드,점수\n사과,3\n".encode("cp949"))
        self.assertEqual(enc, "CP949")
        self.assertIn("사과", text)
        text, enc = core.decode_bytes("﻿키워드\n사과\n".encode("utf-8"))
        self.assertEqual(text.splitlines()[0], "키워드")

    def test_csv_with_title_header_and_noise_columns(self):
        csv_text = (
            "2026년 키워드 목록,,,\n"
            ",,,\n"
            "번호,키워드,검색량,등록일\n"
            "1,강아지 사료,1200,2026-01-02\n"
            "2,고양이 모래,\"3,400\",2026-01-03\n"
            "3,키워드,0,2026-01-04\n"
            "4,강아지 사료,5,2026-01-05\n"
            "5,여름 휴가,77,2026.01.06\n"
        )
        rows, delim = core.read_csv_rows(csv_text)
        self.assertEqual(delim, ",")
        lay = core.detect_layout(rows)
        self.assertEqual(lay.skip_top, 2)
        self.assertTrue(lay.has_header)
        self.assertEqual(lay.selected, [1])
        kws = core.extract_keywords(rows, lay.skip_top, lay.has_header, lay.selected)
        self.assertEqual(kws, ["강아지 사료", "고양이 모래", "여름 휴가"])

    def test_csv_without_hints(self):
        rows, _ = core.read_csv_rows("상품;가격\n사과;1000\n배;2000\n")
        lay = core.detect_layout(rows)
        self.assertTrue(lay.has_header)  # header on top of a numeric column
        self.assertEqual(lay.selected, [0])
        self.assertEqual(core.extract_keywords(rows, lay.skip_top, lay.has_header, lay.selected), ["사과", "배"])

    def test_group_column(self):
        rows, _ = core.read_csv_rows(
            "Idx,Keyword,Field\n1,알파벳,역사\n2,율리시스,문학\n3,복제,과학\n4,토라,종교\n"
            "5,함무라비 법전,역사\n6,오만과 편견,문학\n7,블랙홀,과학\n8,탈무드,종교\n")
        lay = core.detect_layout(rows)
        self.assertEqual((lay.selected, lay.group_col), ([1], 2))
        entries = core.extract_entries(rows, lay.skip_top, lay.has_header, lay.selected, group_col=lay.group_col)
        self.assertEqual(entries[:2], [("알파벳", "역사"), ("율리시스", "문학")])
        # without a hinted header, a column of short repeated values is guessed as the group
        rows, _ = core.read_csv_rows("".join(f"키워드{i},분야{i % 3}\n" for i in range(12)))
        lay = core.detect_layout(rows)
        self.assertEqual((lay.selected, lay.group_col), ([0], 1))
        # a single keyword column has no group
        self.assertIsNone(core.detect_layout(core.read_csv_rows("사과\n배\n포도\n감\n")[0]).group_col)

    def test_single_column_no_header(self):
        rows, _ = core.read_csv_rows("사과\n배\n포도\n")
        lay = core.detect_layout(rows)
        self.assertFalse(lay.has_header)
        self.assertEqual(core.extract_keywords(rows, 0, False, lay.selected), ["사과", "배", "포도"])

    def test_hint_class(self):
        self.assertEqual(core.hint_class("검색 키워드"), "kw")
        self.assertEqual(core.hint_class("키워드 검색량"), "other")
        self.assertEqual(core.hint_class("Keyword"), "kw")
        self.assertEqual(core.hint_class("No."), "other")
        self.assertIsNone(core.hint_class("사과"))

    def test_broken_surrogate(self):
        self.assertEqual(core.split_manual("Jazz \ud83d\nTango"), ["Jazz", "Tango"])
        self.assertEqual(core.clean("Jazz \U0001f3b7"), "Jazz \U0001f3b7")

    def test_joiners(self):
        family, persian = "\U0001f468\u200d\U0001f469\u200d\U0001f467", "\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645"
        self.assertEqual(core.split_manual(f"{family}\n{persian}\n{persian.replace(chr(0x200c), '')}"), [family, persian])
        self.assertEqual(core.clean("Ja\u200bzz"), "Jazz")

    def test_surrounding_quotes(self):
        self.assertEqual(core.clean('"Apple"'), "Apple")
        self.assertEqual(core.clean('"Heroes" vs "Villains"'), '"Heroes" vs "Villains"')
        self.assertEqual(core.clean("'Schindler's List'"), "Schindler's List")

    def test_cut_off_utf16(self):
        text, enc = core.decode_bytes("사과\n배\n".encode("utf-16") + b"\n")
        self.assertEqual((core.parse_txt(text), enc), (["사과", "배"], "UTF-16"))

    def test_decode_cp1252(self):
        text, enc = core.decode_bytes("Hamlet\r\nTo be\u2026 or not to be\r\n".encode("cp1252"))
        self.assertEqual((len(core.parse_txt(text)), enc), (2, "Windows-1252"))

    def test_csv_cr_line_ends(self):
        rows, _ = core.read_csv_rows("Keyword,Field\rApple,Fruit\rBear,Animal\r")
        self.assertEqual(rows, [["Keyword", "Field"], ["Apple", "Fruit"], ["Bear", "Animal"]])

    def test_csv_space_after_delimiter(self):
        rows, _ = core.read_csv_rows('No, Keyword, Field\n1, "Paris, Texas", "Film"\n')
        self.assertEqual(rows[1], ["1", "Paris, Texas", "Film"])

    def test_delimiter_with_quoted_word_in_a_note(self):
        for note in ('an album, "modal", from 1959', "an album, 'modal', from 1959"):
            for d in ";\t|":
                text = "\n".join(d.join(r) for r in [("Topic", "Notes", "Field"), ("Kind of Blue", note, "Music")]
                                 + [(f"Topic {i}", "none", "Film") for i in range(20)])
                self.assertEqual(core.read_csv_rows(text)[1], d)

    def test_delimiter_tie(self):
        self.assertEqual(core.read_csv_rows("Dvorak, Antonin;Music\nPlath, Sylvia;Literature\n")[1], ";")
        self.assertEqual(core.read_csv_rows("Jazz;1,50\nTides;2,25\n")[1], ";")
        self.assertEqual(core.read_csv_rows("Apple,a;b\nBear,c;d\n")[1], ",")

    def test_cell_kind_numbers(self):
        for v in ("12", "1,234.5", "-3%", "1,50", "1.234,56", "8.80123E+12"):
            self.assertEqual(core.cell_kind(v), "num", v)
        for v in ("3D", "1,2,3", "Apollo 11", "1E5"):
            self.assertEqual(core.cell_kind(v), "text", v)

    def test_cell_kind_dates(self):
        for v in ("2026-12-21", "2026년 12월 21일", "10:30", "12/25/2026", "25.12.2026", "1/4/2027 09:30",
                  "2026-01-02T10:00:00Z", "2026-01-02T10:00:00.123+09:00", "2026-01-02 10:00 AM", "2026-01-02 오전 10:00",
                  "5-Jan-26", "5 January 2026", "Jan 5, 2026", "2026-01", "2026년 1월"):
            self.assertEqual(core.cell_kind(v), "date", v)
        for v in ("9/11", "Catch-22", "1984년", "May 1968", "March"):
            self.assertNotEqual(core.cell_kind(v), "date", v)

    def test_header_names_are_whole_words(self):
        for first in ("Wordsworth", "Country music", "Time travel", "The Time Machine", "Frankenstein", "시간 여행"):
            rows, _ = core.read_csv_rows(first + "\nKeats\nByron\n")
            self.assertFalse(core.detect_layout(rows).has_header, first)
        for first in ("Keyword", "Main topic", "search_keyword", "Topic (EN)", "Topic1", "Titles", "Book titles", "Authors", "Keyword list", "createdDate", "검색 키워드", "키워드 목록"):
            rows, _ = core.read_csv_rows(first + "\nKeats\nByron\n")
            self.assertTrue(core.detect_layout(rows).has_header, first)
        self.assertIsNone(core.hint_class("Country"))
        rows, _ = core.read_csv_rows("Titles,Authors\nDune,Frank Herbert\nEmma,Jane Austen\n")
        self.assertEqual(core.detect_layout(rows).selected, [0])

    def test_id_and_link_columns(self):
        for name in ("Topic ID", "Topic URL", "keyword_id", "Item No."):
            self.assertEqual(core.hint_class(name), "other", name)
        rows, _ = core.read_csv_rows("Yes or No\nKeats\nByron\n")
        self.assertFalse(core.detect_layout(rows).has_header)

    def test_category_name_column(self):
        rows, _ = core.read_csv_rows("topic_name,category_name\n" + "".join(f"Topic {i}x,Field {'abc'[i % 3]}\n" for i in range(12)))
        lay = core.detect_layout(rows)
        self.assertEqual((lay.selected, lay.group_col), ([0], 1))
        self.assertEqual((core.hint_class("분야 이름"), core.hint_class("설명"), core.hint_class("이름")), ("other", "other", "kw"))

    def test_group_column_without_header(self):
        rows, _ = core.read_csv_rows("".join(f"Topic {i}x,{('Music', 'Science', 'History')[i % 3]}\n" for i in range(12)))
        lay = core.detect_layout(rows)
        self.assertEqual((lay.has_header, lay.selected, lay.group_col), (False, [0], 1))

    def test_title_row_with_blank_notes(self):
        rows, _ = core.read_csv_rows("My reading list,\nKeyword,Note\nApple,\nBanana,\nCherry,\nGrape,red\n")
        lay = core.detect_layout(rows)
        self.assertEqual((lay.skip_top, lay.has_header, lay.selected), (1, True, [0]))
        rows, _ = core.read_csv_rows("Hamlet,\nDune,\nTides,check date\nTango,\n")  # a list without a header
        self.assertEqual(core.detect_layout(rows).skip_top, 0)

    def test_header_names_with_a_remark(self):
        for first in ("분류코드,장소", "Category code,Place", "title_ko,genre_ko,note_ko", "제목_영문"):
            body = "\nDune\nEmma\n" if "," not in first else "\nA-01,Paris\nB-02,Rome\n"
            rows, _ = core.read_csv_rows(first + body)
            self.assertTrue(core.detect_layout(rows).has_header, first)
        rows, _ = core.read_csv_rows("Time code\nDune\nEmma\n")
        self.assertFalse(core.detect_layout(rows).has_header)

    def test_joined_header_names(self):
        rows, _ = core.read_csv_rows("id,songtitle,artist\n1,Yesterday,Beatles\n2,Imagine,Lennon\n")
        self.assertEqual(core.detect_layout(rows).selected, [1])
        for first, header in (("Hashtags", True), ("Subcategories", True), ("Garfield", False), ("Entitled", False)):
            rows, _ = core.read_csv_rows(first + "\nKeats\nByron\n")
            self.assertEqual(core.detect_layout(rows).has_header, header, first)

    def test_tag_after_another_name(self):
        self.assertEqual([core.hint_class(h) for h in ("Category Tag", "Price Tag", "Tag", "Topic Tag")], ["other", "other", "kw", "kw"])

    def test_long_category_names(self):
        for h in ("main_category_name", "Category Names", "Category Name (EN)"):
            self.assertEqual(core.hint_class(h), "other", h)
        self.assertEqual(core.hint_class("topic name"), "kw")

    def test_quotes_inside_quotes(self):
        self.assertEqual(core.clean("'Rock 'n' Roll'"), "Rock 'n' Roll")
        self.assertEqual(core.clean('"The "Best" Movie"'), 'The "Best" Movie')
        self.assertEqual(core.clean("'Dogs' and 'Cats'"), "'Dogs' and 'Cats'")

    def test_delimiter_inside_quotes(self):
        self.assertEqual(core.read_csv_rows('Topic,Notes\nKind of Blue,"1959; modal; jazz; trumpet"\nHamlet\nDune\nTides\n')[1], ",")

    def test_quotes_inside_a_cell_after_a_space(self):
        rows, _ = core.read_csv_rows('No, Keyword, Field\n1, "Weird Al" Yankovic, Music\n2, "a ""b"", c", Film\n')
        self.assertEqual([r[1] for r in rows], ["Keyword", '"Weird Al" Yankovic', 'a "b", c'])
        rows, _ = core.read_csv_rows('Topic, Note\nApple, "unclosed\nBear, x\nCat, y\n')
        self.assertEqual(len(rows), 4)

    def test_time_range_is_text(self):
        self.assertEqual([core.cell_kind(v) for v in ("10:00-12:00", "10:00", "2026-01-02 10:00+09:00")], ["text", "date", "date"])

    def test_short_year_dates(self):
        self.assertEqual([core.cell_kind(v) for v in ("1/5/26", "12/25/26", "9/11")], ["date", "date", "text"])

    def test_decode_curly_apostrophe(self):
        for s in ("Schindler\u2019s List", "\u201cHeroes\u201d \u2013 Don\u2019t"):
            self.assertEqual(core.decode_bytes(s.encode("cp1252")), (s, "Windows-1252"))

    def test_first_keyword_that_ends_in_code(self):
        rest = ",Software\nLow-code,Software\nWebhook,Software\nServerless,Cloud\nRegion,Cloud\nBucket,Cloud\n"
        for first in ("No-code", "Source code", "Time value"):
            lay = core.detect_layout(core.read_csv_rows(first + rest)[0])
            self.assertEqual((lay.has_header, lay.selected, lay.group_col), (False, [0], 1), first)

    def test_time_range_column(self):
        for first in ("시간대,과목", "Slot,Subject"):
            lay = core.detect_layout(core.read_csv_rows(first + "\n10:00-12:00,수학\n13:00-15:00,영어\n")[0])
            self.assertEqual((lay.has_header, lay.selected), (True, [1]), first)
        for text in ("10:00-12:00\n13:00-15:00\n", "번호,시간대\n1,10:00-12:00\n2,13:00-15:00\n"):  # nothing else to import
            rows, _ = core.read_csv_rows(text)
            lay = core.detect_layout(rows)
            self.assertEqual(core.extract_keywords(rows, lay.skip_top, lay.has_header, lay.selected), ["10:00-12:00", "13:00-15:00"])
        for text in ("시간대,강연\n10:00-12:00,Introduction to the History of Western Classical Music\n"
                     "13:00-15:00,A Beginner's Guide to Contemporary Korean Literature\n",
                     "시간,메모\n10:00-12:00,회의\n13:00-15:00,점검\n"):  # long texts, or a name unrelated to keywords
            lay = core.detect_layout(core.read_csv_rows(text)[0])
            self.assertEqual((lay.has_header, lay.selected), (True, [1]), text)

    def test_subtitle_and_hashtag_columns(self):
        for first in ("id,title,subtitle", "id,title,hashtags", "id,hashtags,count", "id,topic,subtopic"):
            rows, _ = core.read_csv_rows(first + "\n1,Sapiens,A Brief History of Humankind\n2,Cosmos,A Personal Voyage\n")
            self.assertEqual(core.detect_layout(rows).selected, [1], first)
        rows, _ = core.read_csv_rows("번호,해시태그1,해시태그2\n1,여행,맛집\n2,카페,맛집\n3,바다,일상\n4,등산,일상\n5,독서,맛집\n6,영화,일상\n")
        lay = core.detect_layout(rows)
        self.assertEqual((lay.selected, lay.group_col), ([1, 2], None))  # repeated hashtags are no field

    def test_group_name_column(self):
        for first, selected in (("번호,아이돌 그룹 이름,소속사", [1]), ("Rank,Boy Group Name,Agency", [1]), ("제목,아이돌 그룹 이름,소속사", [0])):
            rows, _ = core.read_csv_rows(first + "\n1,방탄소년단,하이브\n2,에스파,SM\n")
            self.assertEqual(core.detect_layout(rows).selected, selected, first)

    def test_group_name_of_two_words(self):
        for first in ("Group Name,Country", "Class Name,Country", "그룹 이름,소속사", "그룹명,소속사"):
            rows, _ = core.read_csv_rows(first + "\nBTS,Korea\nABBA,Sweden\nQueen,UK\nOasis,UK\n")
            lay = core.detect_layout(rows)
            self.assertEqual((lay.has_header, lay.selected, lay.group_col), (True, [0], None), first)
            self.assertEqual(core.extract_keywords(rows, lay.skip_top, lay.has_header, lay.selected),
                             ["BTS", "ABBA", "Queen", "Oasis"])
        # the group is the field next to a keyword column, or to a column with more different values
        for first in ("Student,Class Name", "Topic,Group Name", "주제,그룹명", "student_en,class_name_en"):
            rows, _ = core.read_csv_rows(first + "\n" + "".join(f"Name {i}x,Class {'abc'[i % 3]}\n" for i in range(6)))
            self.assertEqual(core.detect_layout(rows).selected, [0], first)
        self.assertEqual(core.detect_layout(core.read_csv_rows("Student,Class Name\nKim,Red\nLee,Blue\n")[0]).selected, [0])
        lay = core.detect_layout(core.read_csv_rows("Class Name,Student\n" + "".join(f"Class {'abc'[i % 3]},Name {i}x\n" for i in range(6)))[0])
        self.assertEqual((lay.selected, lay.group_col), ([1], 0))
        # a long text is compared too, and only one of two such columns is taken
        for text in ("Question,Class Name\n" + "".join(f"{q} did the Roman Empire fall in the fifth century?,Class {'AB'[i % 2]}\n"
                                                       for i, q in enumerate(("Why", "How", "When", "Where"))),
                     "Group Name,Class Name\nRed Team,Class A\nBlue Team,Class B\nGreen Team,Class A\nGold Team,Class B\n"):
            lay = core.detect_layout(core.read_csv_rows(text)[0])
            self.assertEqual((lay.selected, lay.group_col), ([0], 1), text)
        self.assertEqual([core.hint_class(h) for h in ("Group", "그룹", "Class", "Group Name")], ["other", "other", "other", "maybe"])

    def test_category_names_with_underscores(self):
        for first in ("product_name,subcategory_name", "title_en,category_name_en", "title_ko,category_name_ko"):
            rows, _ = core.read_csv_rows(first + "\nSofa,Seating\nLamp,Lighting\n")
            self.assertEqual(core.detect_layout(rows).selected, [0], first)
        self.assertEqual(core.hint_class("topic_en_id"), "other")

    def test_tags_after_another_name(self):
        for first in ("Topic,Category Tags", "제목,카테고리 태그", "제목,카테고리태그"):
            rows, _ = core.read_csv_rows(first + "\nDune,SF\nEmma,Romance\n")
            self.assertEqual(core.detect_layout(rows).selected, [0], first)
        self.assertEqual([core.hint_class(h) for h in ("Tags", "Topic Tags", "인기 태그")], ["kw", "kw", "kw"])

    def test_delimiter_inside_quotes_around_a_part_of_a_cell(self):
        rows, _ = core.read_csv_rows('No, Title, Year\n1, "Paris, Texas" (film), 1984\n2, Dune, 2021\n')
        self.assertEqual(rows, [["No", "Title", "Year"], ["1", "Paris, Texas (film)", "1984"], ["2", "Dune", "2021"]])

    def test_short_year_dates_with_dots(self):
        self.assertEqual([core.cell_kind(v) for v in ("5.1.26", "5-1-26", "5.1.26 14:30", "1.5.2", "1.26.10")],
                         ["date", "date", "date", "text", "text"])
        lay = core.detect_layout(core.read_csv_rows("Titel;Datum\nDune;5.1.26\nEmma;12.1.26\nTides;3.2.26\nTango;8.2.26\n")[0])
        self.assertEqual((lay.has_header, lay.selected), (True, [0]))

    def test_delimiter_inside_quotes_of_several_lines(self):
        rows, delim = core.read_csv_rows('Topic,Notes\nKind of Blue,"1959; modal;\njazz; trumpet"\nHamlet\nDune\nTides\n')
        self.assertEqual((delim, rows[:2]), (",", [["Topic", "Notes"], ["Kind of Blue", "1959; modal; jazz; trumpet"]]))

    def test_title_row_above_names_with_a_remark(self):
        rows, _ = core.read_csv_rows("영화 목록\ntitle_ko,note_ko\nDune\nEmma\nTango,재관람\n")
        lay = core.detect_layout(rows)
        self.assertEqual((lay.skip_top, lay.has_header, lay.selected), (1, True, [0]))

    def test_header_names_in_other_languages(self):
        for first in ("title_fr,genre_fr", "title_zh_cn,genre_zh_cn", "title_en_us,genre_en_us"):
            lay = core.detect_layout(core.read_csv_rows(first + "\nAmélie,Comédie\nIntouchables,Drame\n")[0])
            self.assertEqual((lay.has_header, lay.selected), (True, [0]), first)

    def test_quotes_that_are_no_pair(self):
        self.assertEqual(core.clean("'Tis the season for 'joy'"), "'Tis the season for 'joy'")

    def test_decode_western_letters_that_look_korean(self):
        for s in ("Schindler\u2019s List\r\n\u00c5land\r\n", "Hors d\u2019\u0153uvre"):
            self.assertEqual(core.decode_bytes(s.encode("cp1252")), (s, "Windows-1252"))
        self.assertEqual(core.decode_bytes("論語\n".encode("cp949")), ("論語\n", "CP949"))

    def test_search_form(self):
        for query, word in (("\u1109\u1161\u1100\u116a", "사과"), ("Ｂｉｇ", "Big Bang"), ("Big\u200b Bang", "Big Bang"),
                            ("big  bang", "Big Bang"), ('"heroes"', '"Heroes" vs "Villains"')):
            self.assertIn(core.search_form(query), core.search_form(word))

    def test_check_samples_with_other_punctuation(self):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "tools"))
        from check_samples import check
        self.assertEqual(check(["Hundred Years War"], ["Hundred Years' War"], 0.45),
                         ([], [], [], [(1.0, "Hundred Years' War", "Hundred Years War")], []))
        self.assertEqual(check(["Big Bang"], ["Big-Bang"], 0.45), (["Big-Bang"], [], [], [], []))

    def test_txt_and_manual(self):
        self.assertEqual(core.parse_txt("# 주석\n사과\n\n배\n사과\n"), ["사과", "배"])
        self.assertEqual(core.parse_txt("사과, 배, 포도"), ["사과", "배", "포도"])
        self.assertEqual(core.split_manual("사과, 배\n포도"), ["사과", "배", "포도"])
        self.assertEqual(core.split_manual("서울, 부산", split_commas=False), ["서울, 부산"])


class DialogTest(unittest.TestCase):
    """Runs the real methods of the dialogs with stand-ins for the windows, so that nothing is shown."""

    @staticmethod
    def window(**values):
        return mock.Mock(**{name + ".return_value": value for name, value in values.items()})

    def test_dialog_on_a_lower_second_monitor(self):
        import app
        d = self.window(winfo_width=900, winfo_height=900)
        d.master = self.window(winfo_rootx=3000, winfo_rooty=331, winfo_width=1040, winfo_height=660)
        d.master.s = 1.0
        d.move_within = lambda *a: app._Dialog.move_within(d, *a)
        with mock.patch.object(app, "work_area", return_value=(2560, 0, 4480, 1040)):
            app._Dialog.show(d)
        d.geometry.assert_called_once_with("+3070+108")
        if sys.platform == "win32":  # the real call, without the estimate behind it
            import ctypes
            win = mock.Mock(spec=["winfo_id"])
            win.winfo_id.return_value = ctypes.windll.user32.GetDesktopWindow()
            left, top, right, bottom = app.work_area(win, 1.0)
            self.assertTrue(left < right and top < bottom)

    def test_import_window_that_got_taller(self):
        import app
        d = self.window(winfo_viewable=True, winfo_width=1000, winfo_height=860, winfo_x=460, winfo_y=64)
        d.master.s = 1.5
        d.update_idletasks.side_effect = lambda: d.winfo_height.configure_mock(return_value=960)
        d.move_within = lambda *a: app._Dialog.move_within(d, *a)
        with mock.patch.object(app, "work_area", return_value=(0, 0, 1920, 1020)):
            app._Dialog.keep_on_screen(d)
        d.geometry.assert_called_once_with("+460+12")

        d = mock.Mock(text="a,b\n1,2\n", delim_labels=["auto"], col_vars=[], rows=[["a"]], _busy=False)
        d.delim_var.get.return_value = "auto"
        d.skip_var.get.return_value = 0
        d.header_var.get.return_value = False
        d.group_index.return_value = None
        app.CsvImportDialog.relayout(d)
        self.assertEqual(d.keep_on_screen.call_count, 1)
        app.CsvImportDialog.reparse(d)
        self.assertEqual(d.keep_on_screen.call_count, 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
