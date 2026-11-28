import unittest

from xupon.voice_interaction.speech_output.reactions import ExpressionTrack, IncrementalSpeechParser, prepare_speech


class ReactionsTests(unittest.TestCase):
    def test_every_catalog_tag_survives_stream_splits_and_selects_its_own_pose(self):
        from pathlib import Path
        import json
        catalog = json.loads((Path(__file__).resolve().parents[2] / "contracts/expressions.json").read_text())
        for tag, entry in {**catalog["moods"], **catalog["reactions"]}.items():
            with self.subTest(tag=tag):
                parser = IncrementalSpeechParser()
                track = ExpressionTrack()
                for char in f"[{tag}] Olá":
                    _, speech = parser.feed(char)
                    track.add(speech)
                self.assertEqual(parser.visible_text, "Olá")
                self.assertEqual(track.at(0), tag)
                self.assertEqual(prepare_speech(f"[{entry['label']}] Olá")[0], "Olá")

    def test_aligned_mid_sentence_gesture_restores_the_surrounding_style(self):
        track = ExpressionTrack("[sad] Oi [laughing] sim [neutral tone] fim.")
        track.align({"chars": ["Oi ", "[lau"], "char_start_times_ms": [0, 600]}, 0)
        track.align({"chars": ["ghing]", " sim ", "[neutral tone]", " fim"],
                     "char_start_times_ms": [0, 200, 2500, 2590]}, .7)
        self.assertEqual([track.at(t) for t in (0, .59, .61, 2.2, 3.3)],
                         ["sad", "sad", "laughs", "sad", "neutral"])

    def test_incremental_parser_handles_every_split_without_leaking_partial_tags(self):
        examples = [
            '[proclamação] Eu sou Xupon! [ofendido] Botzinho? [risada] Certo.',
            '  [espanto] Nossa!\n[pausa curta] Use [1, 2]. [normal] Pronto.  ',
            r'Escreva \[risada] e [door slamming].',
            '[encantado] Programação é ótima! [gargalhada]',
        ]
        for text in examples:
            expected = prepare_speech(text)
            for position in range(len(text) + 1):
                parser = IncrementalSpeechParser()
                deltas = [parser.feed(text[:position]), parser.feed(text[position:]), parser.finish()]
                self.assertEqual(tuple(''.join(delta[i] for delta in deltas) for i in (0, 1)), expected)
                self.assertEqual((parser.visible_text, parser.speech_text), expected)
        parser = IncrementalSpeechParser()
        self.assertEqual(parser.feed('[ris'), ('', ''))
        self.assertEqual(parser.feed('ada]'), ('', '[chuckles]'))
        self.assertEqual(parser.feed(' Olá'), ('Olá', ' Olá'))

    def test_incremental_unknown_brackets_stay_literal_and_truncated_direction_is_dropped(self):
        parser = IncrementalSpeechParser()
        for char in 'Use [minha_opcao]. [sussur':
            parser.feed(char)
        parser.finish()
        self.assertEqual(parser.visible_text, 'Use [minha_opcao].')
        self.assertEqual(parser.speech_text, 'Use (minha_opcao).')
        self.assertEqual(parser.finish(), ('', ''))
        with self.assertRaises(ValueError):
            parser.feed('tarde')

    def test_plain_answer_and_literal_brackets_keep_display_words(self):
        self.assertEqual(prepare_speech('O resultado é 647.'), ('O resultado é 647.', 'O resultado é 647.'))
        for text in ('O intervalo é [1, 2].', 'Use [minha_opcao] no arquivo.'):
            display, speech = prepare_speech(text)
            self.assertEqual(display, text)
            self.assertEqual(speech, text.replace('[', '(').replace(']', ')'))

    def test_surprise_pause_and_normal_keep_panel_clean(self):
        display, speech = prepare_speech('[espanto] Nossa! [pausa curta] Que notícia boa! [normal] Parabéns.')
        self.assertEqual(display, 'Nossa! Que notícia boa! Parabéns.')
        self.assertEqual(speech, '[surprised] Nossa! [short pause] Que notícia boa! [neutral tone] Parabéns.')

    def test_laugh_and_sigh_are_native_events_not_spoken_imitation(self):
        display, speech = prepare_speech('[risada] Essa foi boa! [suspiro] Vamos tentar de novo.')
        self.assertEqual(display, 'Essa foi boa! Vamos tentar de novo.')
        self.assertEqual(speech, '[chuckles] Essa foi boa! [sighs] Vamos tentar de novo.')
        self.assertNotIn('Ha, ha!', speech)
        self.assertNotIn('Ah...', speech)

    def test_whisper_emphasis_and_portuguese_accents(self):
        display, speech = prepare_speech('[sussurro] Fale baixo. [ÊNFASE] Preste atenção. [normal] Certo.')
        self.assertEqual(display, 'Fale baixo. Preste atenção. Certo.')
        self.assertEqual(speech, '[whispering] Fale baixo. [emphatic] Preste atenção. [neutral tone] Certo.')

    def test_legacy_events_and_aliases_are_translated_to_eleven_tags(self):
        for event, expected in (('laugh', 'laughing'), ('chuckle', 'chuckles'), ('sigh', 'sighs'),
                                ('gasp', 'gasps'), ('breath', 'inhales deeply'), ('cough', 'coughs'),
                                ('throat-clearing', 'clears throat'), ('short pause', 'short pause')):
            self.assertEqual(prepare_speech(f'[{event}] Olá.'), ('Olá.', f'[{expected}] Olá.'))
        display, speech = prepare_speech('[laughing] Boa! [whispering] Oi! [medium pause] Certo.')
        self.assertEqual(display, 'Boa! Oi! Certo.')
        self.assertEqual(speech, '[laughing] Boa! [whispering] Oi! [short pause] Certo.')

    def test_unrecognized_directions_remain_text_and_cannot_inject_audio_tags(self):
        display, speech = prepare_speech('[espanto] Use [door slamming] e [1, 2].')
        self.assertEqual(display, 'Use [door slamming] e [1, 2].')
        self.assertEqual(speech, '[surprised] Use (door slamming) e (1, 2).')
        self.assertEqual(prepare_speech(r'Escreva \[risada].')[0], r'Escreva \[risada].')

    def test_styles_and_events_without_words_leave_empty_display(self):
        for text in ('[espanto] [normal]', '[risada] [suspiro] [pausa longa]'):
            display, _ = prepare_speech(text)
            self.assertEqual(display, '')

    def test_persona_can_change_intention_mid_answer_without_speaking_directions(self):
        display, speech = prepare_speech(
            '[proclamação] Eu sou Xupon! [ofendido] Botzinho? Exijo respeito! '
            '[ameaça] Contemple [pausa curta] a ruína dos bugs. '
            '[encantado] Essa recursão é elegante. [triunfo] Resolvido! [gargalhada] '
            '[resmungo] Agora, organizar arquivos... [normal] Pronto.')
        self.assertEqual(display, 'Eu sou Xupon! Botzinho? Exijo respeito! Contemple a ruína dos bugs. '
                         'Essa recursão é elegante. Resolvido! Agora, organizar arquivos... Pronto.')
        self.assertIn('[proud, grandiose, projecting with rising emphasis]', speech)
        self.assertIn('[indignant, quick, higher pitched, clipped consonants]', speech)
        self.assertIn('[curious, enthusiastic, explaining patiently]', speech)
        self.assertIn('[annoyed, muttering, trailing off]', speech)
        self.assertIn('Contemple [short pause] a ruína dos bugs.', speech)
        self.assertIn('Resolvido! [laughing]', speech)
        self.assertTrue(speech.endswith('[neutral tone] Pronto.'))


if __name__ == '__main__':
    unittest.main()
