import ast
from pathlib import Path
import unittest
from unittest.mock import Mock


def load_pair_scorer(namespace):
    relative_paths = (
        'screening_runner.py',
        'script/screening_runner.py',
        'prototypes/submodules/android-apps-similarity/script/screening_runner.py',
    )
    test_path = Path(globals().get('__file__', 'test_screening_feature_metrics.py')).resolve()
    for directory in (*test_path.parents, Path.cwd()):
        for relative_path in relative_paths:
            path = directory / relative_path
            if path.is_file():
                tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
                names = {'default_feature_metrics', 'calculate_pair_score'}
                functions = [
                    node for node in tree.body
                    if isinstance(node, ast.FunctionDef) and node.name in names
                ]
                module = ast.Module(body=functions, type_ignores=[])
                exec(compile(module, str(path), 'exec'), namespace)
                return namespace['calculate_pair_score']
    raise FileNotFoundError('screening_runner.py')


class FeatureMetricsTest(unittest.TestCase):
    def test_partial_registry_adds_metric_and_preserves_jaccard(self):
        """Check metric dispatch on one pair with stubbed feature extraction and handlers."""
        features_a = ('shared', 'first')
        features_b = ('shared', 'second')
        jaccard = Mock(return_value=1 / 3)
        custom = Mock(return_value=0.25)
        namespace = dict.fromkeys((
            'cosine_similarity', 'containment_similarity', 'dice_similarity',
            'overlap_similarity', 'shared_count_similarity', 'levenshtein_similarity',
        ))
        namespace.update(
            jaccard_similarity=jaccard,
            _aggregate_features_cached=lambda app, layers: app['features'],
        )
        score = load_pair_scorer(namespace)
        app_a = {'features': features_a}
        app_b = {'features': features_b}

        def pair_score(metric, **kwargs):
            return score(app_a, app_b, metric, ['code'], 0.5, 1, 1, 1, **kwargs)

        registry = {'custom': custom}
        self.assertEqual(pair_score('custom', feature_metrics=registry), 0.25)
        custom.assert_called_once_with(features_a, features_b)
        self.assertEqual(pair_score('jaccard', feature_metrics={'jaccard': custom}), 0.25)
        with self.assertRaisesRegex(ValueError, 'Unsupported screening metric'):
            pair_score('unknown', feature_metrics=registry)

        baseline = pair_score('jaccard')
        self.assertEqual(baseline, 1 / 3)
        jaccard.reset_mock()
        try:
            extended = pair_score('jaccard', feature_metrics=registry)
        except ValueError as error:
            self.fail(f'Adding a custom metric disabled built-in jaccard: {error}')
        self.assertEqual(extended, baseline)
        jaccard.assert_called_once_with(features_a, features_b)


if __name__ == '__main__':
    unittest.main()
