"""Проверки встроенных и зарегистрированных метрик и наличия обоих путей APK для GED."""

import ast
from pathlib import Path
import unittest
from unittest.mock import Mock


BUILTIN_HANDLERS = {
    'jaccard': 'jaccard_similarity',
    'cosine': 'cosine_similarity',
    'containment': 'containment_similarity',
    'dice': 'dice_similarity',
    'overlap': 'overlap_similarity',
    'shared_count': 'shared_count_similarity',
    'levenshtein': 'levenshtein_similarity',
    'edit_distance': 'levenshtein_similarity',
}


class PairScoreTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        here = Path(__file__).resolve().parent if '__file__' in globals() else Path.cwd()
        locations = (
            'screening_runner.py',
            'script/screening_runner.py',
            'prototypes/submodules/android-apps-similarity/script/screening_runner.py',
        )
        source = next(
            (directory / location
             for directory in (here, *here.parents, Path.cwd())
             for location in locations
             if (directory / location).is_file()),
            None,
        )
        if source is None:
            raise FileNotFoundError('screening_runner.py')
        tree = ast.parse(source.read_text(encoding='utf-8'), filename=str(source))
        functions = [
            node for node in tree.body
            if isinstance(node, ast.FunctionDef)
            and node.name in {'calculate_pair_score', 'default_feature_metrics'}
        ]
        cls.dispatch_code = compile(ast.Module(body=functions, type_ignores=[]), str(source), 'exec')

    def setUp(self):
        self.app_a = {'apk_path': 'a.apk', 'features': {'shared', 'left'}}
        self.app_b = {'apk_path': 'b.apk', 'features': {'shared', 'right'}}
        self.ged = Mock(return_value=0.625)
        self.handlers = {
            name: Mock(return_value=(index + 1) / 10)
            for index, name in enumerate(dict.fromkeys(BUILTIN_HANDLERS.values()))
        }
        self.handlers['jaccard_similarity'].side_effect = lambda a, b: len(a & b) / len(a | b)
        namespace = {
            **self.handlers,
            '_aggregate_features_cached': lambda app, layers: app['features'],
            'calculate_cfg_ged_similarity': self.ged,
        }
        exec(self.dispatch_code, namespace)
        self.calculate = namespace['calculate_pair_score']

    def score(self, metric, **kwargs):
        return self.calculate(self.app_a, self.app_b, metric, ['code'], 0.8, 30, 2, 3, **kwargs)

    def test_default_registry_preserves_builtin_dispatch_and_jaccard_score(self):
        for metric, name in BUILTIN_HANDLERS.items():
            with self.subTest(metric=metric):
                handler = self.handlers[name]
                handler.reset_mock()
                expected = 1 / 3 if metric == 'jaccard' else handler.return_value
                self.assertEqual(self.score(metric), expected)
                handler.assert_called_once_with(self.app_a['features'], self.app_b['features'])

    def test_registration_changes_score_for_same_pair_and_registry_controls_jaccard(self):
        registry = {}
        with self.assertRaisesRegex(ValueError, "Unsupported screening metric: 'probe'"):
            self.score('probe', feature_metrics=registry)
        with self.assertRaisesRegex(ValueError, "Unsupported screening metric: 'jaccard'"):
            self.score('jaccard', feature_metrics=registry)

        probe = Mock(side_effect=lambda a, b: len(a & b) / 2)
        registered_jaccard = Mock(return_value=0.75)
        registry.update(probe=probe, jaccard=registered_jaccard)
        self.assertEqual(self.score('probe', feature_metrics=registry), 0.5)
        self.assertEqual(self.score('jaccard', feature_metrics=registry), 0.75)
        for handler in (probe, registered_jaccard):
            handler.assert_called_once_with(self.app_a['features'], self.app_b['features'])
        self.assertEqual(self.score('jaccard'), 1 / 3)

    def test_ged_preserves_score_with_both_apk_paths(self):
        self.assertEqual(self.score('ged'), 0.625)
        self.ged.assert_called_once_with(
            apk_a='a.apk', apk_b='b.apk', ins_block_sim_threshold=0.8,
            ged_timeout_sec=30, processes_count=2, threads_count=3,
        )

    def test_ged_raises_when_either_apk_path_is_missing(self):
        for record in (self.app_a, self.app_b):
            with self.subTest(apk=record['apk_path']):
                apk_path = record.pop('apk_path')
                try:
                    with self.assertRaisesRegex(ValueError, 'apk_path'):
                        self.score('ged')
                finally:
                    record['apk_path'] = apk_path
        self.ged.assert_not_called()


if __name__ == '__main__':
    unittest.main(verbosity=2)
