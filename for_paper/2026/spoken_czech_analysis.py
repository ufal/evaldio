from itertools import combinations
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats
import matplotlib.pyplot as plt


DOMAINS = ['Comprehensibility', 'Foreign_Accent', 'Overall_Proficiency']
DOMAIN_LABELS = {
    'Comprehensibility': 'Comprehensibility',
    'Foreign_Accent': 'Foreign accent',
    'Overall_Proficiency': 'Overall Czech proficiency',
}
COLORS = ['#E69F00', '#56B4E9', '#009E73']


def screening_and_profiles(df_ratings, adult_scores, output_dir=Path('outputs')):
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    n_raters = df_ratings['Rater'].nunique()
    n_recordings = df_ratings['Recording'].nunique()
    expected_cells = n_raters * n_recordings * len(DOMAINS)
    missing_cells = int(df_ratings[DOMAINS].isna().sum().sum())
    print(f'Missing ratings: {missing_cells}/{expected_cells} ({missing_cells / expected_cells:.1%})')

    rater_rows = []
    sensitivity_rows = []
    for domain in DOMAINS:
        by_rater = df_ratings.groupby('Rater')[domain]
        rater_stats = pd.DataFrame({
            'Mean': by_rater.mean(),
            'SD': by_rater.agg(lambda values: values.std(ddof=0)),
            'Minimum': by_rater.min(),
            'Maximum': by_rater.max(),
            'Missing': by_rater.agg(lambda values: values.isna().sum()),
        })
        rater_stats['Range'] = rater_stats['Maximum'] - rater_stats['Minimum']
        rater_stats['Zero_Variance'] = rater_stats['SD'].eq(0)
        rater_stats['Extreme_Missingness'] = rater_stats['Missing'].ge(
            max(1, int(np.ceil(n_recordings * 0.25)))
        )
        for measure in ['Mean', 'SD', 'Range']:
            values = rater_stats[measure].dropna()
            rater_rows.append({
                'Criterion': DOMAIN_LABELS[domain],
                'Measure': measure,
                'Median': values.median(),
                'IQR': values.quantile(0.75) - values.quantile(0.25),
            })

        zero_variance_raters = rater_stats.index[rater_stats['Zero_Variance']]
        primary = df_ratings.groupby('Recording')[domain].mean()
        sensitivity = df_ratings.loc[~df_ratings['Rater'].isin(zero_variance_raters)]
        sensitivity = sensitivity.groupby('Recording')[domain].mean()
        primary_rank = primary.rank(ascending=False, method='average')
        sensitivity_rank = sensitivity.rank(ascending=False, method='average')
        sensitivity_rows.append({
            'Criterion': DOMAIN_LABELS[domain],
            'Zero-variance raters': int(rater_stats['Zero_Variance'].sum()),
            'Raters with extreme missingness': int(rater_stats['Extreme_Missingness'].sum()),
            'Max mean shift after exclusion': float((primary - sensitivity).abs().max()),
            'Max rank shift after exclusion': float((primary_rank - sensitivity_rank).abs().max()),
        })

    df_rater_summary = pd.DataFrame(rater_rows)
    df_screening_sensitivity = pd.DataFrame(sensitivity_rows)
    print('\nRater-level distributions (median and IQR across raters):')
    print(df_rater_summary.to_string(index=False, float_format=lambda x: f'{x:.2f}'))
    print('\nRater screening and zero-variance sensitivity:')
    print(df_screening_sensitivity.to_string(index=False, float_format=lambda x: f'{x:.2f}'))
    print('Extreme missingness is defined as at least 25% of a rater’s recordings missing for a criterion.')
    print('All raters are retained in the primary summaries and analyses.')

    for domain in DOMAINS:
        mean = df_ratings.groupby('Rater')[domain].transform('mean')
        sd = df_ratings.groupby('Rater')[domain].transform(lambda values: values.std(ddof=0))
        z_column = f'{domain}_z'
        z = (df_ratings[domain] - mean) / sd.replace(0, np.nan)
        df_ratings[z_column] = z.mask(sd.eq(0) & df_ratings[domain].notna(), 0)

    profile_rows = []
    for recording, recording_rows in df_ratings.groupby('Recording'):
        for domain in DOMAINS:
            values = recording_rows[domain].dropna()
            profile_rows.append({
                'Recording': recording,
                'Criterion': domain,
                'Student mean': values.mean(),
                'Student SD': values.std(ddof=1),
                'Student median': values.median(),
                'Student IQR': values.quantile(0.75) - values.quantile(0.25),
                'Within-rater z mean': recording_rows[f'{domain}_z'].mean(),
            })
    df_recording_profiles = pd.DataFrame(profile_rows)
    df_recording_profiles['Expert score (0–100 source scale)'] = (
        df_recording_profiles['Recording'].map(adult_scores)
    )
    df_recording_profiles['Recording'] = pd.to_numeric(df_recording_profiles['Recording'])
    ordering = (
        df_recording_profiles[df_recording_profiles['Criterion'].eq('Overall_Proficiency')]
        .set_index('Recording')['Student mean'].sort_values(ascending=False).index.tolist()
    )
    df_recording_profiles['Recording'] = pd.Categorical(
        df_recording_profiles['Recording'], categories=ordering, ordered=True
    )
    df_recording_profiles = df_recording_profiles.sort_values(
        ['Recording', 'Criterion']
    ).reset_index(drop=True)
    df_table1 = df_recording_profiles.pivot(
        index='Recording', columns='Criterion',
        values=['Student mean', 'Student SD', 'Student median', 'Student IQR', 'Within-rater z mean']
    )
    df_table1.columns = [
        f'{DOMAIN_LABELS[domain]} {measure}'
        for measure, domain in df_table1.columns
    ]
    df_table1.insert(
        0, 'Adult expert score (0–100 source scale)',
        [adult_scores[int(recording)] for recording in df_table1.index]
    )
    df_table1 = df_table1.reindex(ordering)
    print('\nTable 1: Recording overview (expert scores stay on their source scale):')
    print(df_table1.to_string(float_format=lambda x: f'{x:.2f}'))
    print('\nRecording-level profiles (expert scores remain on their source 0–100 scale):')
    print(df_recording_profiles.to_string(index=False, float_format=lambda x: f'{x:.2f}'))

    fig, axes = plt.subplots(1, 3, figsize=(18, 7), sharey=True)
    for ax, domain, color in zip(axes, DOMAINS, COLORS):
        groups = [
            df_ratings.loc[df_ratings['Recording'].eq(recording), domain].dropna().to_numpy()
            for recording in ordering
        ]
        positions = np.arange(len(ordering))
        ax.boxplot(groups, vert=False, positions=positions, widths=0.55, showfliers=False)
        rng = np.random.default_rng(42)
        for y, values in zip(positions, groups):
            ax.scatter(
                values, y + rng.uniform(-0.15, 0.15, len(values)),
                s=7, alpha=0.16, color=color, edgecolors='none'
            )
        means = [np.mean(values) for values in groups]
        ax.scatter(means, positions, color='black', marker='D', s=22, label='Student mean', zorder=4)
        ax.set_xlim(1, 10)
        ax.set_xticks(range(1, 11))
        ax.set_xlabel('Student rating (1–10)')
        ax.set_title(DOMAIN_LABELS[domain])
        ax.set_yticks(positions, [f'R{int(recording)}' for recording in ordering])
        expert_ax = ax.twiny()
        expert_ax.set_xlim(0, 100)
        expert_ax.scatter(
            [adult_scores[int(recording)] for recording in ordering],
            positions, marker='*', color='#D55E00', s=55, label='Adult expert (0–100%)', zorder=5
        )
        expert_ax.set_xlabel('Adult expert score (0–100%)')
        expert_ax.tick_params(axis='x', labelsize=8)
    from matplotlib.lines import Line2D

    fig.legend(
        [Line2D([0], [0], color='black', marker='D', linestyle='none'),
         Line2D([0], [0], color='#D55E00', marker='*', linestyle='none')],
        ['Student mean', 'Adult expert (0–100%)'],
        loc='upper center', ncol=2
    )
    fig.suptitle('Student rating distributions by recording and criterion', y=1.05)
    fig.tight_layout(rect=(0, 0, 1, 0.94))
    fig.savefig(output_dir / 'fig1_recording_profiles.png', dpi=150, bbox_inches='tight')
    plt.close(fig)
    return df_rater_summary, df_screening_sensitivity, df_recording_profiles


def disagreement_profiles(df_ratings, output_dir=Path('outputs')):
    z_rows = []
    for domain in DOMAINS:
        z_column = f'{domain}_z'
        if z_column not in df_ratings:
            mean = df_ratings.groupby('Rater')[domain].transform('mean')
            sd = df_ratings.groupby('Rater')[domain].transform(lambda values: values.std(ddof=0))
            z = (df_ratings[domain] - mean) / sd.replace(0, np.nan)
            df_ratings[z_column] = z.mask(sd.eq(0) & df_ratings[domain].notna(), 0)
        for recording, group in df_ratings.groupby('Recording'):
            values = group[z_column].dropna()
            z_rows.append({
                'Recording': recording,
                'Criterion': domain,
                'Z-score SD': values.std(ddof=0),
                'Z-score IQR': values.quantile(0.75) - values.quantile(0.25),
            })
    df_disagreement = pd.DataFrame(z_rows)
    thresholds = df_disagreement.groupby('Criterion')['Z-score SD'].transform(
        lambda values: values.quantile(0.75)
    )
    low_thresholds = df_disagreement.groupby('Criterion')['Z-score SD'].transform(
        lambda values: values.quantile(0.25)
    )
    df_disagreement['Dispersion flag'] = np.select(
        [df_disagreement['Z-score SD'].ge(thresholds),
         df_disagreement['Z-score SD'].le(low_thresholds)],
        ['Higher dispersion', 'Lower dispersion'],
        default='Typical dispersion'
    )
    print('Within-rater standardized disagreement by recording:')
    print(df_disagreement.to_string(index=False, float_format=lambda x: f'{x:.3f}'))
    heatmap = df_disagreement.pivot(index='Recording', columns='Criterion', values='Z-score SD')
    fig, ax = plt.subplots(figsize=(8, 6))
    image = ax.imshow(heatmap.to_numpy(), aspect='auto', cmap='magma')
    ax.set_xticks(range(len(heatmap.columns)), [DOMAIN_LABELS[d] for d in heatmap.columns], rotation=20, ha='right')
    ax.set_yticks(range(len(heatmap.index)), [f'R{int(r)}' for r in heatmap.index])
    for row in range(heatmap.shape[0]):
        for col in range(heatmap.shape[1]):
            ax.text(col, row, f'{heatmap.iloc[row, col]:.2f}', ha='center', va='center', color='white')
    fig.colorbar(image, ax=ax, label='Across-rater SD of within-rater z-scores')
    ax.set_title('Recording-level listener disagreement')
    fig.tight_layout()
    Path(output_dir).mkdir(parents=True, exist_ok=True)
    fig.savefig(Path(output_dir) / 'recording_disagreement_heatmap.png', dpi=150, bbox_inches='tight')
    plt.close(fig)
    return df_disagreement


def criterion_alignment(df_ratings, adult_scores, n_boot=2000, output_dir=Path('outputs')):
    means = df_ratings.groupby('Recording')[DOMAINS].mean()
    means['Adult expert'] = means.index.map(adult_scores)
    ranks = means[DOMAINS].rank(ascending=False, method='average')
    df_rank_divergence = pd.DataFrame({
        'Recording': ranks.index,
        'Foreign accent rank': ranks['Foreign_Accent'].to_numpy(),
        'Comprehensibility rank': ranks['Comprehensibility'].to_numpy(),
        'Accent–comprehensibility rank gap': (
            ranks['Foreign_Accent'] - ranks['Comprehensibility']
        ).to_numpy(),
    }).sort_values(
        'Accent–comprehensibility rank gap',
        key=lambda values: values.abs(), ascending=False
    )
    print('Recording-level rank divergence (largest accent/comprehensibility gaps first):')
    print(df_rank_divergence.to_string(index=False))
    pairs = list(combinations(means.columns, 2))
    rng = np.random.default_rng(42)
    correlation_rows = []
    for left, right in pairs:
        x, y = means[left].to_numpy(dtype=float), means[right].to_numpy(dtype=float)
        tau = stats.kendalltau(x, y, variant='b').statistic
        rho = stats.spearmanr(x, y).statistic
        boot_tau, boot_rho = [], []
        for _ in range(n_boot):
            indices = rng.choice(len(x), len(x), replace=True)
            if np.unique(x[indices]).size > 1 and np.unique(y[indices]).size > 1:
                boot_tau.append(stats.kendalltau(x[indices], y[indices], variant='b').statistic)
                boot_rho.append(stats.spearmanr(x[indices], y[indices]).statistic)
        tau_ci = np.nanpercentile(boot_tau, [2.5, 97.5]) if boot_tau else [np.nan, np.nan]
        rho_ci = np.nanpercentile(boot_rho, [2.5, 97.5]) if boot_rho else [np.nan, np.nan]
        correlation_rows.append({
            'Measure pair': f'{DOMAIN_LABELS.get(left, left)} – {DOMAIN_LABELS.get(right, right)}',
            'Kendall tau-b': tau,
            'Tau-b 95% recording-bootstrap CI': f'[{tau_ci[0]:.3f}, {tau_ci[1]:.3f}]',
            'Spearman rho': rho,
            'Rho 95% recording-bootstrap CI': f'[{rho_ci[0]:.3f}, {rho_ci[1]:.3f}]',
        })
    df_correlations = pd.DataFrame(correlation_rows)

    model_rows = []
    try:
        import statsmodels.formula.api as smf

        model_data = df_ratings[['Rater', 'Recording', 'Overall_Proficiency',
                                 'Comprehensibility', 'Foreign_Accent']].dropna().copy()
        for column in ['Overall_Proficiency', 'Comprehensibility', 'Foreign_Accent']:
            sd = model_data[column].std(ddof=0)
            model_data[f'z_{column}'] = (
                (model_data[column] - model_data[column].mean()) / sd if sd else 0
            )
        model = smf.mixedlm(
            'z_Overall_Proficiency ~ z_Comprehensibility + z_Foreign_Accent',
            model_data, groups=np.ones(len(model_data)), re_formula='0',
            vc_formula={
                'Rater': '0 + C(Rater)',
                'Recording': '0 + C(Recording)',
            }
        ).fit(reml=False, method='lbfgs')
        for term in ['z_Comprehensibility', 'z_Foreign_Accent']:
            model_rows.append({
                'Predictor': term.removeprefix('z_'),
                'Standardized estimate': model.fe_params[term],
                '95% CI lower': model.conf_int().loc[term, 0],
                '95% CI upper': model.conf_int().loc[term, 1],
                'p-value': model.pvalues[term],
            })
        df_model = pd.DataFrame(model_rows)
    except ImportError:
        df_model = pd.DataFrame(columns=[
            'Predictor', 'Standardized estimate', '95% CI lower', '95% CI upper', 'p-value'
        ])
        print('\nMixed-effects model skipped: statsmodels is not installed.')
    except Exception as error:
        df_model = pd.DataFrame(columns=[
            'Predictor', 'Standardized estimate', '95% CI lower', '95% CI upper', 'p-value'
        ])
        print(f'\nMixed-effects model could not be fit: {error}')

    model_table = df_model.rename(columns={'Predictor': 'Measure pair'}).copy()
    model_table['Measure pair'] = 'Mixed model: ' + model_table['Measure pair']
    for column in df_correlations.columns:
        if column not in model_table:
            model_table[column] = np.nan
    for column in model_table.columns:
        if column not in df_correlations:
            df_correlations[column] = np.nan
    df_table3 = pd.concat([df_correlations, model_table[df_correlations.columns]], ignore_index=True)
    print('Table 3: Recording-level correlations and standardized mixed-model estimates')
    print(df_table3.to_string(index=False, float_format=lambda x: f'{x:.3f}'))

    standardized = (means - means.mean()) / means.std(ddof=0).replace(0, np.nan)
    plot_order = ['Foreign_Accent', 'Comprehensibility', 'Overall_Proficiency', 'Adult expert']
    fig, ax = plt.subplots(figsize=(9, 6))
    x_positions = np.arange(len(plot_order))
    for recording, row in standardized.iterrows():
        ax.plot(x_positions, row[plot_order].to_numpy(dtype=float), marker='o', alpha=0.8,
                label=f'R{int(recording)}')
    ax.set_xticks(x_positions, [DOMAIN_LABELS.get(name, name) for name in plot_order])
    ax.set_ylabel('Standardized recording-level score')
    ax.set_title('Student–expert profiles across the eight recordings')
    ax.axhline(0, color='#7F7F7F', linewidth=0.8, linestyle=':')
    ax.legend(ncol=2, fontsize=8)
    fig.tight_layout()
    Path(output_dir).mkdir(parents=True, exist_ok=True)
    fig.savefig(Path(output_dir) / 'fig3_criterion_alignment.png', dpi=150, bbox_inches='tight')
    plt.close(fig)
    return df_table3, df_model
