import unittest
from unittest.mock import patch
from contextlib import redirect_stdout
from io import StringIO
from tempfile import TemporaryDirectory
import warnings

import numpy as np
import pandas as pd

import spoken_czech_analysis as analysis


class LmmBootstrapTests(unittest.TestCase):
    def setUp(self):
        self.ratings = pd.DataFrame([
            (speaker, rater, speaker + rater)
            for speaker in range(5) for rater in range(4)
            if (speaker, rater) not in {(0, 0), (1, 2), (4, 3)}
        ], columns=['recording_id', 'rater_id', 'score'])
        self.components = {
            'intercept': 7.0,
            'sigma2_speaker': 2.0,
            'sigma2_rater': 0.8,
            'sigma2_error': 1.2,
        }

    def test_parametric_moments_match_crossed_anova(self):
        for ratings in (
            self.ratings,
            pd.DataFrame(
                [(s, r, s + r) for s in range(5) for r in range(4)],
                columns=self.ratings.columns,
            ),
        ):
            speaker, speakers = pd.factorize(ratings['recording_id'])
            rater, raters = pd.factorize(ratings['rater_id'])
            n = len(ratings)
            x_s = np.eye(len(speakers))[speaker]
            x_r = np.eye(len(raters))[rater]
            centering = np.eye(n) - np.ones((n, n)) / n
            projections = [
                x_s @ np.linalg.inv(x_s.T @ x_s) @ x_s.T - (np.ones((n, n)) / n),
                x_r @ np.linalg.inv(x_r.T @ x_r) @ x_r.T - (np.ones((n, n)) / n),
                centering,
            ]
            covariance_parts = [x_s @ x_s.T, x_r @ x_r.T, np.eye(n)]
            coefficients = np.array([
                [np.trace(projection @ covariance) for covariance in covariance_parts]
                for projection in projections
            ])
            rng = np.random.default_rng(42)
            simulated = (
                self.components['intercept']
                + rng.normal(0, np.sqrt(2.0), (12, len(speakers)))[:, speaker]
                + rng.normal(0, np.sqrt(0.8), (12, len(raters)))[:, rater]
                + rng.normal(0, np.sqrt(1.2), (12, n))
            )
            moments = np.array([
                np.einsum('bi,ij,bj->b', simulated, projection, simulated)
                for projection in projections
            ])
            expected = np.maximum(np.linalg.solve(coefficients, moments).T, 0)
            actual = analysis._parametric_lmm_bootstrap(
                ratings, self.components, 12, np.random.default_rng(42)
            )
            np.testing.assert_allclose(actual, expected, atol=1e-12)

    def test_parametric_interval_and_reproducibility(self):
        with patch.object(analysis, '_fit_lmm_variance_components', return_value=self.components):
            rows = analysis._lmm_panel_reliability(
                self.ratings, [1, 5, 90], 'test', n_boot=1000
            )
            repeat = analysis._lmm_panel_reliability(
                self.ratings, [1, 5, 90], 'test', n_boot=1000
            )
        self.assertEqual(rows, repeat)
        for row in rows:
            p = row['Panel Size']
            self.assertAlmostEqual(row['ICC_LMM'], 2 / (2 + 2 / p))
            self.assertLessEqual(row['ICC_LMM 95% CI lower'], row['ICC_LMM 95% CI upper'])
            self.assertTrue(np.isfinite(row['ICC_LMM 95% CI lower']))

    def test_cluster_resamples_whole_raters_with_distinct_ids(self):
        class FixedRng:
            def integers(self, high, size):
                return np.array([0, 0, 1, 2])

        with patch.object(
            analysis, '_fit_lmm_variance_components', return_value=self.components
        ) as fit:
            rows = analysis._lmm_panel_reliability(
                self.ratings, [1, 5], 'test', n_boot=1,
                rng=FixedRng(), bootstrap_type='cluster'
            )
        sampled = fit.call_args_list[1].args[0]
        first_id = self.ratings['rater_id'].iloc[0]
        original_first = self.ratings[self.ratings['rater_id'].eq(first_id)]
        for new_id in (0, 1):
            selected = sampled[sampled['rater_id'].eq(new_id)]
            self.assertEqual(selected['recording_id'].tolist(), original_first['recording_id'].tolist())
            self.assertEqual(selected['score'].tolist(), original_first['score'].tolist())
        self.assertEqual(sampled['rater_id'].nunique(), 4)
        self.assertEqual(rows[0]['ICC_LMM 95% CI lower'], rows[0]['ICC_LMM'])

    def test_invalid_type_and_constant_data(self):
        with self.assertRaises(ValueError):
            analysis._lmm_panel_reliability(self.ratings, [1], 'test', bootstrap_type='bad')
        constant = self.ratings.assign(score=1)
        row = analysis._lmm_panel_reliability(constant, [1], 'test')[0]
        self.assertTrue(np.isnan(row['ICC_LMM']))
        self.assertTrue(np.isnan(row['ICC_LMM 95% CI lower']))

    def test_real_reml_fits_work_with_both_methods(self):
        rng = np.random.default_rng(99)
        ratings = pd.DataFrame([
            (s, r, 5 + s * 0.6 + r * 0.2 + rng.normal(0, 0.3))
            for s in range(8) for r in range(6)
            if (s, r) not in {(0, 0), (1, 2), (4, 3)}
        ], columns=self.ratings.columns)
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')
            for bootstrap_type in ('parametric', 'cluster'):
                rows = analysis._lmm_panel_reliability(
                    ratings, [1, 5, 90], 'test', n_boot=10,
                    bootstrap_type=bootstrap_type,
                )
                for row in rows:
                    self.assertTrue(np.isfinite(row['ICC_LMM']))
                    self.assertTrue(np.isfinite(row['ICC_LMM 95% CI lower']))
                    self.assertTrue(np.isfinite(row['ICC_LMM 95% CI upper']))

    def test_figures_use_selected_method_and_preserve_correlations(self):
        rng = np.random.default_rng(42)
        recordings = [f'A2-220919_{i + 1:02d}-task1' for i in range(5)]
        students = pd.DataFrame([
            {
                'Recording': recording,
                'Rater': rater,
                **{domain: i + rng.normal() for domain in analysis.DOMAINS},
            }
            for i, recording in enumerate(recordings) for rater in range(4)
        ])
        measures = [
            *analysis.EXPERT_CRITERIA, 'Expert_Task2_Global_Percent',
            'Expert_Full_Exam_Percent',
        ]
        experts = pd.DataFrame([
            {
                'Recording': recording,
                'expert id': rater,
                **{measure: i + rng.normal() for measure in measures},
            }
            for i, recording in enumerate(recordings) for rater in range(4)
            if not (i == 0 and rater == 0)
        ])
        for bootstrap_type in ('parametric', 'cluster'):
            labels_by_file = {}

            def capture_figure(fig, filename, **kwargs):
                labels_by_file[filename.name] = fig.axes[0].get_legend_handles_labels()[1]

            with TemporaryDirectory() as output_dir, redirect_stdout(StringIO()), \
                    patch.object(analysis, '_save_figure', side_effect=capture_figure), \
                    patch.object(analysis, '_fit_lmm_variance_components', return_value=self.components):
                result = analysis.parallel_panel_reliability_analysis(
                    students, experts, output_dir=output_dir,
                    student_panel_sizes=[1, 3], expert_panel_sizes=[1, 3],
                    n_sims=10, n_boot=3, bootstrap_type=bootstrap_type,
                )
            for filename in (
                'fig2_panel_size_calibration.pdf',
                'fig2_student_criteria_panel_size.pdf',
                'fig2_expert_criteria_panel_size.pdf',
            ):
                self.assertIn(f'95% {bootstrap_type} bootstrap CI', labels_by_file[filename])
            self.assertIn('fig2_panel_size_calibration_spearman.pdf', labels_by_file)
            self.assertEqual(set(result['Correlation']), {'Pearson', 'Spearman'})


if __name__ == '__main__':
    unittest.main()
