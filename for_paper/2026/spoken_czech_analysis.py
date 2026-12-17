from itertools import combinations
from pathlib import Path
import re
import warnings

import numpy as np
import pandas as pd
from scipy import stats
import matplotlib.pyplot as plt
import krippendorff


DOMAINS = ['Comprehensibility', 'Foreign_Accent', 'Overall_Proficiency']
DOMAIN_LABELS = {
    'Comprehensibility': 'Comprehensibility',
    'Foreign_Accent': 'Foreign accent',
    'Overall_Proficiency': 'Overall Czech proficiency',
}
COLORS = ['#E69F00', '#56B4E9', '#009E73']
RECORDING_KEY_ALIASES = {'A2-220919_03': 'A2-221205_01'}
EXPERT_CRITERIA = [
    f'{scope}: {criterion}'
    for scope, criterion in [
        ('Task1', 'Personal info'),
        ('Task1', 'Habits & events'),
        ('Task1', 'Likes & abilities'),
        ('Task2', 'Situation handling'),
        ('Task2', 'Everyday functions'),
        ('Task3', 'Asking'),
        ('Task3', 'Opinioning'),
        ('Global', 'Interaction'),
        ('Global', 'Lexical range'),
        ('Global', 'Descriptive phrases'),
        ('Global', 'Syntax'),
        ('Global', 'Intelligible speech'),
        ('Global', 'Pronounciation'),
        ('Global', 'Cohesion'),
    ]
]
EXPERT_CRITERION_MAX = dict(zip(
    EXPERT_CRITERIA, [2, 2, 2, 2, 1, 2, 1, 1, 2, 2, 2, 1, 2, 1]
))
EXPERT_SCORE_CRITERIA = [
    EXPERT_CRITERIA[index - 1] for index in [4, 5, 8, 9, 10, 11, 12, 13, 14]
]


def _save_figure(fig, pdf_path, **kwargs):
    kwargs['dpi'] = 300
    fig.savefig(pdf_path, **kwargs)
    fig.savefig(Path(pdf_path).with_suffix('.png'), **kwargs)


def recording_key(recording):
    match = re.search(r'(A\d+).*?(\d{6}_\d{2})', str(recording))
    key = f'{match.group(1)}-{match.group(2)}' if match else None
    return RECORDING_KEY_ALIASES.get(key, key)


def load_student_ratings(tsv_candidates=None):
    tsv_candidates = tsv_candidates or [Path('students.tsv'), Path('for_paper/2026/students.tsv')]
    tsv_path = next((path for path in tsv_candidates if path.exists()), None)
    if tsv_path is None:
        raise FileNotFoundError(
            'Could not find students.tsv; run this notebook from the repository '
            'or for_paper/2026 directory'
        )
    raw = pd.read_csv(tsv_path, sep='\t')
    print(f'Raw shape: {raw.shape}  ({raw.shape[0]} raters × {raw.shape[1]} columns)')
    records = []
    for column in raw.columns:
        recording, criterion = column.rsplit(' [', 1)
        match = re.search(r'(A\d+-\d{6}_\d{2}-task\d+)', str(recording))
        records.append({
            'column': column,
            'Recording': match.group(1) if match else None,
            'criterion': criterion.rstrip(']'),
        })
    column_metadata = pd.DataFrame(records)
    recording_ids = column_metadata['Recording'].drop_duplicates().tolist()
    if column_metadata['Recording'].isna().any():
        raise ValueError('Could not identify all recording IDs in students.tsv')

    criterion_map = {
        'Srozumitelnost': 'Comprehensibility',
        'Přízvuk': 'Foreign_Accent',
        'Čeština': 'Overall_Proficiency',
    }
    column_metadata['domain'] = column_metadata['criterion'].map(criterion_map)
    unknown = column_metadata.loc[column_metadata['domain'].isna(), 'criterion'].unique().tolist()
    if unknown:
        raise ValueError(f'Unknown rating criteria in students.tsv: {unknown}')

    raw.index.name = 'Rater'
    df_ratings = (
        raw.reset_index()
        .melt(id_vars='Rater', var_name='column', value_name='score')
        .merge(column_metadata[['column', 'Recording', 'domain']], on='column')
        .pivot(index=['Rater', 'Recording'], columns='domain', values='score')
        .reset_index()
    )
    df_ratings['Rater'] += 1
    print(
        f'Loaded Student Dataset: {df_ratings.Rater.nunique()} raters × '
        f'{df_ratings.Recording.nunique()} recordings × 3 domains'
    )
    return df_ratings


def load_expert_ratings(experts_tsv_candidates=None):
    experts_tsv_candidates = experts_tsv_candidates or [
        Path('experts.tsv'), Path('for_paper/2026/experts.tsv')
    ]
    experts_tsv_path = next((path for path in experts_tsv_candidates if path.exists()), None)
    if experts_tsv_path is None:
        raise FileNotFoundError('Could not find experts.tsv')
    expert_data = pd.read_csv(experts_tsv_path, sep='\t')
    expert_data.columns = expert_data.columns.astype(str).str.strip()
    required_columns = {'session id', 'expert id'}
    if not required_columns.issubset(expert_data.columns):
        raise ValueError('experts.tsv must contain session id and expert id columns')
    numbered_criteria = [
        column for column in expert_data.columns
        if re.fullmatch(r'criterium\s+\d+', column, flags=re.IGNORECASE)
    ]
    numbered_criterion_map = {
        column: int(re.fullmatch(
            r'criterium\s+(\d+)', column, flags=re.IGNORECASE
        ).group(1))
        for column in numbered_criteria
    }
    if (
        len(numbered_criteria) != len(EXPERT_CRITERIA)
        or set(numbered_criterion_map.values()) != set(range(1, 15))
    ):
        raise ValueError(
            f'Expected 14 numbered expert criteria in experts.tsv, found {len(numbered_criteria)}'
        )
    expert_data = expert_data.rename(columns={
        column: EXPERT_CRITERIA[number - 1]
        for column, number in numbered_criterion_map.items()
    })
    criteria = EXPERT_CRITERIA
    expert_data[criteria] = expert_data[criteria].apply(pd.to_numeric, errors='raise')
    if expert_data[criteria].isna().any().any():
        raise ValueError('Expert criterion scores in experts.tsv must not be missing')
    exceeding_maximum = pd.DataFrame(index=expert_data.index)
    for criterion, maximum in EXPERT_CRITERION_MAX.items():
        if expert_data[criterion].lt(0).any():
            raise ValueError(f'{criterion} scores cannot be negative')
        exceeding_maximum[criterion] = expert_data[criterion].gt(maximum)
    exceeded_count = int(exceeding_maximum.to_numpy().sum())
    if exceeded_count:
        exceeded_criteria = ', '.join(
            exceeding_maximum.columns[exceeding_maximum.any()].tolist()
        )
        warnings.warn(
            f'Capping {exceeded_count} expert ratings above their rubric maximum '
            f'in {exceeded_criteria}.',
            RuntimeWarning,
            stacklevel=2,
        )
        for criterion, maximum in EXPERT_CRITERION_MAX.items():
            expert_data[criterion] = expert_data[criterion].clip(upper=maximum)
    expert_data['Recording_Key'] = expert_data['session id'].map(recording_key)
    if expert_data['Recording_Key'].isna().any():
        raise ValueError('Could not identify all recording IDs in experts.tsv')
    expert_maximum = sum(EXPERT_CRITERION_MAX[criterion] for criterion in EXPERT_SCORE_CRITERIA)
    full_exam_maximum = sum(EXPERT_CRITERION_MAX.values())
    expert_data['Expert_Task2_Global_Percent'] = (
        expert_data[EXPERT_SCORE_CRITERIA].sum(axis=1) / expert_maximum * 100
    )
    expert_data['Expert_Full_Exam_Percent'] = (
        expert_data[criteria].sum(axis=1) / full_exam_maximum * 100
    )
    expert_data['Recording'] = expert_data['session id']
    print(
        f'Loaded Expert Dataset: {expert_data["expert id"].nunique()} experts × '
        f'{expert_data["session id"].nunique()} recordings × '
        f'Task 2/global: {len(EXPERT_SCORE_CRITERIA)} criteria '
        f'({expert_maximum} max points), full exam: {len(criteria)} criteria '
        f'({full_exam_maximum} max points)'
    )
    return expert_data


def merge_ratings(df_student_ratings, df_expert_ratings):
    expert_scores = [
        'Expert_Task2_Global_Percent', 'Expert_Full_Exam_Percent'
    ]
    expert_means = df_expert_ratings.groupby('Recording_Key', as_index=False)[
        expert_scores
    ].mean()
    expert_recordings = (
        df_expert_ratings[['Recording_Key', 'Recording']]
        .drop_duplicates('Recording_Key')
        .set_index('Recording_Key')['Recording']
    )
    expert_means['Recording'] = expert_means['Recording_Key'].map(expert_recordings)
    student_recordings_by_key = {
        recording_key(recording): recording
        for recording in df_student_ratings['Recording'].drop_duplicates()
    }
    df_ratings = df_student_ratings.copy()
    df_ratings['Recording_Key'] = df_ratings['Recording'].map(recording_key)
    df_ratings = df_ratings.merge(
        expert_means[['Recording_Key', *expert_scores]],
        how='left',
        on='Recording_Key',
        validate='many_to_one',
    ).drop(columns='Recording_Key')
    df_ratings = df_ratings.rename(columns={
        'Expert_Task2_Global_Percent': 'Adult_Score',
        'Expert_Full_Exam_Percent': 'Adult_Full_Exam_Score',
    })
    adult_scores = {}
    for row in expert_means.itertuples(index=False):
        recording = student_recordings_by_key.get(row.Recording_Key, row.Recording)
        adult_scores[recording] = row.Expert_Task2_Global_Percent
    matched_recordings = sum(
        recording in adult_scores for recording in student_recordings_by_key.values()
    )
    print(
        f'{matched_recordings}/{len(student_recordings_by_key)} student recordings matched; '
        f'{len(adult_scores) - matched_recordings} expert-only recordings retained'
    )
    print(
        f'Loaded Ratings Dataset: {df_ratings.Rater.nunique()} raters × '
        f'{df_ratings.Recording.nunique()} recordings × 3 domains'
    )
    return df_ratings, adult_scores


def load_ratings(tsv_candidates=None, experts_tsv_candidates=None):
    df_student_ratings = load_student_ratings(tsv_candidates)
    df_expert_ratings = load_expert_ratings(experts_tsv_candidates)
    return merge_ratings(df_student_ratings, df_expert_ratings)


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
    full_exam_scores = df_ratings.groupby('Recording')['Adult_Full_Exam_Score'].first().to_dict()
    df_recording_profiles['Expert Task 2 + Global score (% of 14 max points)'] = (
        df_recording_profiles['Recording'].map(adult_scores)
    )
    df_recording_profiles['Expert full-exam score (% of 23 max points)'] = (
        df_recording_profiles['Recording'].map(full_exam_scores)
    )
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
        0, 'Expert full-exam score (% of 23 max points)',
        [full_exam_scores.get(recording, np.nan) for recording in df_table1.index]
    )
    df_table1.insert(
        0, 'Expert Task 2 + Global score (% of 14 max points)',
        [adult_scores.get(recording, np.nan) for recording in df_table1.index]
    )
    df_table1 = df_table1.reindex(ordering)
    print('\nTable 1: Recording overview (expert percentages with and without Task 1/3):')
    print(df_table1.to_string(float_format=lambda x: f'{x:.2f}'))
    print('\nRecording-level profiles (expert percentages with and without Task 1/3):')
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
        ax.set_yticks(positions, [str(recording) for recording in ordering])
        expert_ax = ax.twiny()
        expert_ax.set_xlim(0, 100)
        expert_points = [
            (position, adult_scores[recording])
            for position, recording in enumerate(ordering)
            if recording in adult_scores
        ]
        if expert_points:
            expert_ax.scatter(
                [score for _, score in expert_points],
                [position for position, _ in expert_points],
                marker='*', color='#D55E00', s=55, label='Adult expert (0–100%)', zorder=5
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
    _save_figure(fig, output_dir / 'fig1_recording_profiles.pdf', dpi=150, bbox_inches='tight')
    plt.close(fig)
    return df_rater_summary, df_screening_sensitivity, df_recording_profiles


def expert_screening_and_profiles(
    df_expert_ratings, df_student_ratings, output_dir=Path('outputs')
):
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    score_columns = {
        'Task 2 + Global (% of maximum)': 'Expert_Task2_Global_Percent',
        'Full exam (% of maximum)': 'Expert_Full_Exam_Percent',
    }
    expert_recordings = set(df_expert_ratings['Recording_Key'].dropna())
    student_recordings = set(
        df_student_ratings['Recording'].map(recording_key).dropna()
    )
    common_recordings = expert_recordings & student_recordings
    print(
        f'\nRecording samples: students={len(student_recordings)}, '
        f'experts={len(expert_recordings)}, shared={len(common_recordings)}, '
        f'expert-only={len(expert_recordings - student_recordings)}, '
        f'union={len(expert_recordings | student_recordings)}'
    )

    expert_ids = df_expert_ratings['expert id'].drop_duplicates()
    recording_keys = df_expert_ratings['Recording_Key'].drop_duplicates()
    expected_cells = len(expert_ids) * len(recording_keys)
    rater_rows = []
    missing_cells = 0
    for label, column in score_columns.items():
        scores_by_expert = df_expert_ratings.pivot(
            index='expert id', columns='Recording_Key', values=column
        ).reindex(index=expert_ids, columns=recording_keys)
        missing_cells += int(scores_by_expert.isna().sum().sum())
        per_expert = pd.DataFrame({
            'Mean': scores_by_expert.mean(axis=1),
            'SD': scores_by_expert.std(axis=1, ddof=0),
            'Range': scores_by_expert.max(axis=1) - scores_by_expert.min(axis=1),
            'Missing': scores_by_expert.isna().sum(axis=1),
        })
        extreme_missingness = int(
            per_expert['Missing'].ge(max(1, int(np.ceil(len(recording_keys) * 0.25)))).sum()
        )
        for measure in per_expert.columns:
            if measure == 'Missing':
                continue
            values = per_expert[measure].dropna()
            rater_rows.append({
                'Score': label,
                'Measure': measure,
                'Median across experts': values.median(),
                'IQR across experts': values.quantile(0.75) - values.quantile(0.25),
                'Zero-variance experts': int(per_expert['SD'].eq(0).sum())
                if measure == 'SD' else np.nan,
                'Experts with extreme missingness': extreme_missingness
                if measure == 'SD' else np.nan,
            })
    print(
        f'Expert total-score ratings: {missing_cells}/'
        f'{expected_cells * len(score_columns)} missing cells across '
        f'{len(expert_ids)} experts × {len(recording_keys)} recordings × '
        f'{len(score_columns)} totals'
    )
    df_expert_rater_summary = pd.DataFrame(rater_rows)
    print('\nExpert-level distributions across the full expert recording sample:')
    print(df_expert_rater_summary.to_string(
        index=False, float_format=lambda x: f'{x:.2f}'
    ))

    profile_rows = []
    for recording_key_value, group in df_expert_ratings.groupby('Recording_Key'):
        row = {
            'Recording': group['Recording'].iloc[0],
            'Recording_Key': recording_key_value,
            'Shared with students': recording_key_value in common_recordings,
            'Expert ratings': group['expert id'].nunique(),
        }
        for label, column in score_columns.items():
            values = group[column].dropna()
            row[f'{label} mean'] = values.mean()
            row[f'{label} SD'] = values.std(ddof=1)
            row[f'{label} median'] = values.median()
            row[f'{label} IQR'] = values.quantile(0.75) - values.quantile(0.25)
        profile_rows.append(row)
    df_expert_recording_profiles = pd.DataFrame(profile_rows)
    df_expert_recording_profiles = df_expert_recording_profiles.sort_values(
        'Full exam (% of maximum) mean', ascending=False
    ).reset_index(drop=True)
    print('\nExpert recording profiles (all recordings, both score totals):')
    print(df_expert_recording_profiles.drop(columns='Recording_Key').to_string(
        index=False, float_format=lambda x: f'{x:.2f}'
    ))

    fig, axes = plt.subplots(1, 2, figsize=(16, 10), sharey=True)
    positions = np.arange(len(df_expert_recording_profiles))
    all_scores = df_expert_ratings[list(score_columns.values())].to_numpy().ravel()
    all_scores = all_scores[np.isfinite(all_scores)]
    x_min = max(0, np.floor((all_scores.min() - 5) / 5) * 5)
    x_max = min(100, np.ceil((all_scores.max() + 5) / 5) * 5)
    if x_min == x_max:
        x_min = max(0, x_min - 5)
        x_max = min(100, x_max + 5)
    for ax, (label, column) in zip(axes, score_columns.items()):
        groups = [
            df_expert_ratings.loc[
                df_expert_ratings['Recording_Key'].eq(recording_key_value), column
            ].dropna().to_numpy()
            for recording_key_value in df_expert_recording_profiles['Recording_Key']
        ]
        boxplot = ax.boxplot(
            groups, vert=False, positions=positions, widths=0.62,
            patch_artist=True, showfliers=False
        )
        for patch in boxplot['boxes']:
            patch.set_facecolor('#D9D9D9')
            patch.set_edgecolor('#333333')
        rng = np.random.default_rng(42)
        for position, values in zip(positions, groups):
            ax.scatter(
                values, position + rng.uniform(-0.12, 0.12, len(values)),
                color='#333333', s=16, alpha=0.65, zorder=3
            )
        ax.set_xlim(x_min, x_max)
        ax.set_xticks(np.arange(x_min, x_max + 1, 5))
        ax.set_xlabel('Expert score (% of rubric maximum)')
        ax.set_title(label)
        ax.grid(axis='x', alpha=0.2)
    axes[0].set_yticks(positions, df_expert_recording_profiles['Recording'].astype(str))
    for tick, shared in zip(
        axes[0].get_yticklabels(), df_expert_recording_profiles['Shared with students']
    ):
        tick.set_fontweight('bold' if shared else 'normal')
    fig.suptitle('Expert total-score distributions across all recordings', y=0.99)
    fig.tight_layout(rect=(0, 0, 1, 0.96))
    _save_figure(
        fig,
        output_dir / 'fig_expert_recording_profiles.pdf',
        dpi=150, bbox_inches='tight'
    )
    plt.close(fig)
    return df_expert_rater_summary, df_expert_recording_profiles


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
    ax.set_yticks(range(len(heatmap.index)), [str(recording) for recording in heatmap.index])
    for row in range(heatmap.shape[0]):
        for col in range(heatmap.shape[1]):
            ax.text(col, row, f'{heatmap.iloc[row, col]:.2f}', ha='center', va='center', color='white')
    fig.colorbar(image, ax=ax, label='Across-rater SD of within-rater z-scores')
    ax.set_title('Recording-level listener disagreement')
    fig.tight_layout()
    Path(output_dir).mkdir(parents=True, exist_ok=True)
    _save_figure(fig, Path(output_dir) / 'recording_disagreement_heatmap.pdf', dpi=150, bbox_inches='tight')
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
        valid = np.isfinite(x) & np.isfinite(y)
        x, y = x[valid], y[valid]
        tau = stats.kendalltau(x, y, variant='b').statistic if len(x) >= 2 else np.nan
        rho = stats.spearmanr(x, y).statistic if len(x) >= 2 else np.nan
        boot_tau, boot_rho = [], []
        for _ in range(n_boot):
            if len(x) < 2:
                break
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
                'Predictor': term[2:] if term.startswith('z_') else term,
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
                label=str(recording))
    ax.set_xticks(x_positions, [DOMAIN_LABELS.get(name, name) for name in plot_order])
    ax.set_ylabel('Standardized recording-level score')
    ax.set_title('Student–expert profiles across the eight recordings')
    ax.axhline(0, color='#7F7F7F', linewidth=0.8, linestyle=':')
    ax.legend(ncol=2, fontsize=8)
    fig.tight_layout()
    Path(output_dir).mkdir(parents=True, exist_ok=True)
    _save_figure(fig, Path(output_dir) / 'fig3_criterion_alignment.pdf', dpi=150, bbox_inches='tight')
    plt.close(fig)
    return df_table3, df_model


def compute_icc(matrix):
    n_targets, n_raters = matrix.shape
    if not np.isfinite(matrix).all() or n_targets < 2 or n_raters < 2:
        raise ValueError('ICC requires at least two targets and two complete raters')
    grand_mean = matrix.mean()
    ms_targets = n_raters * ((matrix.mean(axis=1) - grand_mean) ** 2).sum() / (n_targets - 1)
    ms_raters = n_targets * ((matrix.mean(axis=0) - grand_mean) ** 2).sum() / (n_raters - 1)
    residuals = (
        matrix - matrix.mean(axis=1, keepdims=True)
        - matrix.mean(axis=0, keepdims=True) + grand_mean
    )
    ms_error = (residuals ** 2).sum() / ((n_targets - 1) * (n_raters - 1))
    between = ms_targets - ms_error
    icc21 = between / (
        ms_targets + (n_raters - 1) * ms_error
        + n_raters * (ms_raters - ms_error) / n_targets
    )
    icc2k = between / (ms_targets + (ms_raters - ms_error) / n_targets)
    return icc21, icc2k


def compute_icc_variants(matrix):
    icc21, icc2k = compute_icc(matrix)
    n_targets, n_raters = matrix.shape
    grand_mean = matrix.mean()
    ms_targets = n_raters * ((matrix.mean(axis=1) - grand_mean) ** 2).sum() / (n_targets - 1)
    residuals = (
        matrix - matrix.mean(axis=1, keepdims=True)
        - matrix.mean(axis=0, keepdims=True) + grand_mean
    )
    ms_error = (residuals ** 2).sum() / ((n_targets - 1) * (n_raters - 1))
    between = ms_targets - ms_error
    icc31 = between / (ms_targets + (n_raters - 1) * ms_error)
    icc3k = between / ms_targets if ms_targets else np.nan
    return icc21, icc31, icc2k, icc3k


def krippendorff_alpha_ordinal(matrix):
    matrix = np.asarray(matrix, dtype=float)
    values = matrix[np.isfinite(matrix)]
    if values.size < 2 or np.unique(values).size < 2:
        return np.nan
    return krippendorff.alpha(
        reliability_data=matrix.T,
        level_of_measurement='ordinal',
    )


def reliability_analysis(df_ratings, n_boot=2000, seed=42):
    rng = np.random.default_rng(seed)
    rows = []
    for domain in DOMAINS:
        matrix = df_ratings.pivot(index='Recording', columns='Rater', values=domain).to_numpy()
        complete = np.isfinite(matrix).all(axis=0)
        icc_matrix = matrix[:, complete]
        if icc_matrix.shape[1] < 2:
            raise ValueError(f'{domain} has fewer than two complete raters')
        icc_samples, alpha_samples = [], []
        for _ in range(n_boot):
            sampled_complete = rng.integers(0, icc_matrix.shape[1], size=icc_matrix.shape[1])
            icc_samples.append(compute_icc_variants(icc_matrix[:, sampled_complete]))
            sampled_all = rng.integers(0, matrix.shape[1], size=matrix.shape[1])
            alpha_samples.append(krippendorff_alpha_ordinal(matrix[:, sampled_all]))
        point = compute_icc_variants(icc_matrix)
        icc_ci = np.percentile(icc_samples, [2.5, 97.5], axis=0)
        alpha_ci = np.nanpercentile(alpha_samples, [2.5, 97.5])
        rows.append({
            'Criterion': domain,
            'Krippendorff alpha [95% CI]': (
                f'{krippendorff_alpha_ordinal(matrix):.3f} '
                f'[{alpha_ci[0]:.3f}, {alpha_ci[1]:.3f}]'
            ),
            'ICC(2,1) [95% rater-bootstrap CI]': (
                f'{point[0]:.3f} [{icc_ci[0, 0]:.3f}, {icc_ci[1, 0]:.3f}]'
            ),
            'ICC(3,1)': point[1],
            'Delta ICC(3,1) - ICC(2,1)': point[1] - point[0],
            'ICC group size': icc_matrix.shape[1],
            'ICC(2,k) [complete panel]': point[2],
            'ICC(3,k) [complete panel]': point[3],
        })
    result = pd.DataFrame(rows)
    print('Inter-rater reliability (95% intervals resample raters, not recordings):')
    print(result.to_string(index=False))
    return result


def target_bootstrap_analysis(df_ratings, output_dir=Path('outputs'), n_boot=1000, seed=42):
    rng = np.random.default_rng(seed)
    boot_results = {domain: {'ICC21': [], 'ICC2k': [], 'Alpha': []} for domain in DOMAINS}
    for domain in DOMAINS:
        matrix = df_ratings.pivot(index='Recording', columns='Rater', values=domain).to_numpy()
        for _ in range(n_boot):
            sampled = matrix[rng.choice(matrix.shape[0], size=matrix.shape[0], replace=True)]
            complete = np.isfinite(sampled).all(axis=0)
            if complete.sum() < 2 or np.var(sampled[:, complete]) <= 1e-5:
                continue
            icc21, icc2k = compute_icc(sampled[:, complete])
            boot_results[domain]['ICC21'].append(icc21)
            boot_results[domain]['ICC2k'].append(icc2k)
            boot_results[domain]['Alpha'].append(krippendorff_alpha_ordinal(sampled))

    rows = []
    for domain, measures in boot_results.items():
        rows.append({
            'Criterion': domain,
            **{
                f'{name} mean [95% CI]': (
                    f'{np.mean(values):.3f} '
                    f'[{np.percentile(values, 2.5):.3f}, {np.percentile(values, 97.5):.3f}]'
                )
                for name, values in measures.items()
            },
        })
    summary = pd.DataFrame(rows)
    print('Target-level bootstrap results:')
    print(summary.to_string(index=False))

    fig, axes = plt.subplots(1, 3, figsize=(15, 5))
    for ax, domain in zip(axes, DOMAINS):
        values = boot_results[domain]['Alpha']
        ax.hist(values, bins=30, color=COLORS[0], edgecolor='white', alpha=0.8)
        ci_lo, ci_hi = np.percentile(values, [2.5, 97.5])
        ax.axvline(np.mean(values), color='#D55E00', linewidth=2,
                   label=f'Mean: {np.mean(values):.2f}')
        ax.axvline(ci_lo, color='#E69F00', linestyle='--',
                   label=f'95% CI: [{ci_lo:.2f}, {ci_hi:.2f}]')
        ax.axvline(ci_hi, color='#E69F00', linestyle='--')
        ax.set_title(DOMAIN_LABELS[domain])
        ax.set_xlabel("Krippendorff's alpha")
        ax.set_ylabel('Frequency')
        ax.legend(loc='upper left')
    fig.suptitle("Target-bootstrap distributions of Krippendorff's alpha")
    fig.tight_layout()
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    _save_figure(fig, output_dir / 'fig1_bootstrap_alpha_distributions.pdf', dpi=150, bbox_inches='tight')
    plt.close(fig)
    return summary


def panel_stability_analysis(df_ratings, adult_scores, output_dir=Path('outputs'),
                             panel_sizes=None, n_sims=2000, seed=43):
    panel_sizes = panel_sizes or [5, 10, 15, 20, 25, 30, 40, 50, 60, 75, 90]
    rng = np.random.default_rng(seed)
    recording_order = sorted(df_ratings['Recording'].unique())
    expert = np.array([adult_scores.get(recording, np.nan) for recording in recording_order])
    expert_available = np.isfinite(expert)
    draws = {domain: {size: [] for size in panel_sizes} for domain in DOMAINS}
    for domain in DOMAINS:
        wide = df_ratings.pivot(index='Recording', columns='Rater', values=domain).reindex(recording_order)
        matrix = wide.loc[:, wide.notna().all(axis=0)].to_numpy()
        if matrix.shape[1] < max(size for size in panel_sizes if size < 90):
            raise ValueError(f'{domain} has too few complete raters for panel-size simulation')
        full_means = matrix.mean(axis=1)
        for size in panel_sizes:
            for _ in range(n_sims):
                sampled = rng.choice(matrix.shape[1], size=size, replace=(size == 90))
                panel = matrix[:, sampled]
                panel_means = panel.mean(axis=1)
                metrics = (
                    compute_icc(panel)[1],
                    stats.spearmanr(panel_means, full_means).statistic,
                    np.sqrt(np.mean((panel_means - full_means) ** 2)),
                    stats.kendalltau(
                        panel_means[expert_available], expert[expert_available], variant='b'
                    ).statistic,
                    stats.spearmanr(
                        panel_means[expert_available], expert[expert_available]
                    ).statistic,
                )
                draws[domain][size].append(metrics)

    rows = []
    for domain in DOMAINS:
        for size in panel_sizes:
            values = np.asarray(draws[domain][size])
            ci = np.nanpercentile(values[:, 0], [2.5, 97.5])
            rows.append({
                'Criterion': domain, 'Raters (m)': size,
                'ICC(2,m) mean': np.nanmean(values[:, 0]),
                'ICC 95% lower': ci[0], 'ICC 95% upper': ci[1],
                'Median rank stability rho': np.nanmedian(values[:, 1]),
                'Median RMSD': np.nanmedian(values[:, 2]),
                'Median expert Kendall tau-b': np.nanmedian(values[:, 3]),
                'Median expert Spearman rho': np.nanmedian(values[:, 4]),
            })
    result = pd.DataFrame(rows)
    print('Panel stability summary:')
    print(result.to_string(index=False, float_format=lambda value: f'{value:.3f}'))

    fig, ax = plt.subplots(figsize=(10, 6))
    color_map = dict(zip(DOMAINS, COLORS))
    for domain in DOMAINS:
        subset = result[result['Criterion'].eq(domain)]
        ax.plot(subset['Raters (m)'], subset['ICC(2,m) mean'], marker='o',
                linewidth=2, color=color_map[domain], label=DOMAIN_LABELS[domain])
        ax.fill_between(subset['Raters (m)'], subset['ICC 95% lower'],
                        subset['ICC 95% upper'], color=color_map[domain], alpha=0.16)
    ax.axhline(0.80, color='#7F7F7F', linestyle='--', linewidth=1, label='ICC = 0.80')
    ax.axhline(0.90, color='#009E73', linestyle=':', linewidth=1, label='ICC = 0.90')
    ax.set_xlabel('Adolescent raters in panel (m)')
    ax.set_ylabel('Group-mean reliability ICC(2,m)')
    ax.set_ylim(min(0, result['ICC 95% lower'].min()), 1)
    ax.legend(loc='lower right')
    ax.set_title('Rater panel size and stability')
    fig.tight_layout()
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    _save_figure(fig, output_dir / 'fig2_panel_size_stability.pdf', dpi=150, bbox_inches='tight')
    plt.close(fig)
    return result


def parallel_panel_reliability_analysis(
        df_student_ratings, df_expert_ratings, output_dir=Path('outputs'),
        student_panel_sizes=None, expert_panel_sizes=None, n_sims=2000, seed=43):
    student_panel_sizes = student_panel_sizes or list(range(1, 91))
    expert_panel_sizes = expert_panel_sizes or [1, 2, 3, 4, 5]
    rng = np.random.default_rng(seed)

    student_wide = (
        df_student_ratings
        .pivot(index='Recording', columns='Rater', values='Overall_Proficiency')
        .sort_index()
    )
    student_matrix = student_wide.to_numpy(dtype=float)
    if not np.isfinite(student_matrix).all():
        raise ValueError('Student overall-proficiency ratings must be complete for every rater and recording')
    if student_matrix.shape[1] < max(student_panel_sizes):
        raise ValueError('Student panel sizes cannot exceed the number of available raters')

    expert_scores = df_expert_ratings[['Recording', 'Expert_Task2_Global_Percent']].copy()
    expert_scores['Expert_Task2_Global_Percent'] = pd.to_numeric(
        expert_scores['Expert_Task2_Global_Percent'], errors='raise'
    )
    expert_scores['Recording_Key'] = expert_scores['Recording'].map(recording_key)
    if expert_scores['Recording'].isna().any() or not np.isfinite(
            expert_scores['Expert_Task2_Global_Percent']).all():
        raise ValueError('Expert ratings must have a recording and finite score')
    expert_by_recording = [
        group['Expert_Task2_Global_Percent'].to_numpy(dtype=float)
        for _, group in expert_scores.groupby('Recording', sort=True)
    ]
    if not expert_by_recording or min(map(len, expert_by_recording)) < max(expert_panel_sizes):
        raise ValueError('Each recording must have enough expert ratings for the requested panels')
    n_expert_recordings = len(expert_by_recording)
    expert_group_name = f'Experts ({n_expert_recordings} recordings)'

    student_keys = set(student_wide.index.map(recording_key))
    shared_keys = student_keys.intersection(expert_scores['Recording_Key'].dropna().unique())
    shared_recordings = [
        recording for recording in student_wide.index
        if recording_key(recording) in shared_keys
    ]
    shared_student_matrix = student_wide.loc[shared_recordings].to_numpy(dtype=float)
    shared_expert_by_key = {
        key: group['Expert_Task2_Global_Percent'].to_numpy(dtype=float)
        for key, group in expert_scores.loc[
            expert_scores['Recording_Key'].isin(shared_keys)
        ].groupby('Recording_Key')
    }
    shared_expert_by_recording = [
        shared_expert_by_key[recording_key(recording)]
        for recording in shared_recordings
    ]
    if not shared_recordings or min(map(len, shared_expert_by_recording)) < max(
            expert_panel_sizes):
        raise ValueError(
            'Shared recordings and enough assigned experts per recording '
            'are required for the sensitivity analysis'
        )
    if len(shared_recordings) < 2:
        raise ValueError('At least two shared recordings are required to calculate correlations')
    sensitivity_group_name = f'Experts ({len(shared_recordings)} shared recordings)'

    correlation_functions = {
        'Pearson': stats.pearsonr,
        'Spearman': stats.spearmanr,
    }

    def parallel_correlations(panel_a, panel_b, correlation):
        valid = np.ones(panel_a.shape[0], dtype=bool)
        if correlation == 'Spearman':
            panel_a = stats.rankdata(panel_a, axis=1)
            panel_b = stats.rankdata(panel_b, axis=1)
        valid &= (np.ptp(panel_a, axis=1) > 0) & (np.ptp(panel_b, axis=1) > 0)
        correlations = np.full(panel_a.shape[0], np.nan)
        if not valid.any():
            return correlations
        panel_a, panel_b = panel_a[valid], panel_b[valid]
        function = stats.pearsonr
        try:
            values = function(panel_a, panel_b, axis=1).statistic
        except TypeError:
            values = np.array([
                function(panel_a_row, panel_b_row).statistic
                for panel_a_row, panel_b_row in zip(panel_a, panel_b)
            ])
        correlations[valid] = values
        return correlations

    rows = []
    for group_name, panel_sizes, ratings_by_recording in (
            ('Students', student_panel_sizes, None),
            (expert_group_name, expert_panel_sizes, expert_by_recording),
            (sensitivity_group_name, expert_panel_sizes, shared_expert_by_recording)):
        for panel_size in panel_sizes:
            if group_name == 'Students':
                samples_a = rng.integers(
                    student_matrix.shape[1], size=(n_sims, panel_size)
                )
                samples_b = rng.integers(
                    student_matrix.shape[1], size=(n_sims, panel_size)
                )
                panel_a = student_matrix[:, samples_a].mean(axis=2).T
                panel_b = student_matrix[:, samples_b].mean(axis=2).T
            else:
                panel_a = np.empty((n_sims, len(ratings_by_recording)))
                panel_b = np.empty_like(panel_a)
                for recording_index, scores in enumerate(ratings_by_recording):
                    samples_a = rng.integers(
                        len(scores), size=(n_sims, panel_size)
                    )
                    samples_b = rng.integers(
                        len(scores), size=(n_sims, panel_size)
                    )
                    panel_a[:, recording_index] = scores[samples_a].mean(axis=1)
                    panel_b[:, recording_index] = scores[samples_b].mean(axis=1)

            for correlation in correlation_functions:
                values = parallel_correlations(panel_a, panel_b, correlation)
                valid = values[np.isfinite(values)]
                if not len(valid):
                    print(
                        f'No defined {correlation.lower()} correlations for '
                        f'{group_name.lower()} panel size {panel_size}; '
                        'reporting undefined reliability'
                    )
                    lower = upper = median = np.nan
                else:
                    lower, upper = np.percentile(valid, [2.5, 97.5])
                    median = np.median(valid)
                rows.append({
                    'Correlation': correlation,
                    'Rater Group': group_name,
                    'Panel Size': panel_size,
                    'Median Reliability': median,
                    '95% CI lower': lower,
                    '95% CI upper': upper,
                })

    result = pd.DataFrame(rows)
    print('Symmetric parallel-panel reliability summary:')
    print(result.to_string(index=False, float_format=lambda value: f'{value:.3f}'))

    criterion_rows = []
    for domain in DOMAINS:
        criterion_wide = (
            df_student_ratings
            .pivot(index='Recording', columns='Rater', values=domain)
            .reindex(index=student_wide.index, columns=student_wide.columns)
        )
        matrix = criterion_wide.to_numpy(dtype=float)
        if not np.isfinite(matrix).all():
            raise ValueError(f'Student {domain} ratings must be complete for every rater and recording')
        for panel_size in student_panel_sizes:
            samples_a = rng.integers(matrix.shape[1], size=(n_sims, panel_size))
            samples_b = rng.integers(matrix.shape[1], size=(n_sims, panel_size))
            panel_a = matrix[:, samples_a].mean(axis=2).T
            panel_b = matrix[:, samples_b].mean(axis=2).T
            values = parallel_correlations(panel_a, panel_b, 'Pearson')
            valid = values[np.isfinite(values)]
            if not len(valid):
                print(
                    f'No defined Pearson correlations for {domain} student '
                    f'panel size {panel_size}; reporting undefined reliability'
                )
                lower = upper = median = np.nan
            else:
                lower, upper = np.percentile(valid, [2.5, 97.5])
                median = np.median(valid)
            criterion_rows.append({
                'Criterion': domain,
                'Panel Size': panel_size,
                'Median Reliability': median,
                '95% CI lower': lower,
                '95% CI upper': upper,
            })
    student_criterion_result = pd.DataFrame(criterion_rows)
    print('Student parallel-panel reliability by criterion (Pearson):')
    print(student_criterion_result.groupby('Criterion').agg(
        panel_sizes=('Panel Size', 'count'),
        median_reliability=('Median Reliability', 'median'),
    ).to_string(float_format=lambda value: f'{value:.3f}'))

    expert_measure_columns = [
        *EXPERT_CRITERIA,
        'Expert_Task2_Global_Percent',
        'Expert_Full_Exam_Percent',
    ]
    expert_panel_rows = []
    for measure in expert_measure_columns:
        measure_ratings = df_expert_ratings[['Recording', measure]].copy()
        measure_ratings[measure] = pd.to_numeric(measure_ratings[measure], errors='raise')
        if measure_ratings[measure].isna().any() or not np.isfinite(
                measure_ratings[measure].to_numpy(dtype=float)).all():
            raise ValueError(f'Expert ratings for {measure} must be complete and finite')
        recordings = [
            group[measure].to_numpy(dtype=float)
            for _, group in measure_ratings.groupby('Recording', sort=True)
        ]
        if not recordings or min(map(len, recordings)) < max(expert_panel_sizes):
            raise ValueError(
                f'{measure} must have recordings and enough assigned experts '
                'for the requested panel sizes'
            )
        for panel_size in expert_panel_sizes:
            panel_a = np.empty((n_sims, len(recordings)))
            panel_b = np.empty_like(panel_a)
            for recording_index, scores in enumerate(recordings):
                samples_a = rng.integers(len(scores), size=(n_sims, panel_size))
                samples_b = rng.integers(len(scores), size=(n_sims, panel_size))
                panel_a[:, recording_index] = scores[samples_a].mean(axis=1)
                panel_b[:, recording_index] = scores[samples_b].mean(axis=1)
            values = parallel_correlations(panel_a, panel_b, 'Pearson')
            valid = values[np.isfinite(values)]
            if not len(valid):
                print(
                    f'No defined Pearson correlations for expert measure {measure} '
                    f'at panel size {panel_size}; reporting undefined reliability'
                )
                lower = upper = median = np.nan
            else:
                lower, upper = np.percentile(valid, [2.5, 97.5])
                median = np.median(valid)
            expert_panel_rows.append({
                'Measure': measure,
                'Panel Size': panel_size,
                'Median Reliability': median,
                '95% CI lower': lower,
                '95% CI upper': upper,
            })
    expert_criterion_result = pd.DataFrame(expert_panel_rows)
    expert_criterion_labels = {
        **{criterion: criterion for criterion in EXPERT_CRITERIA},
        'Expert_Task2_Global_Percent': 'Task 2 + Global total (%)',
        'Expert_Full_Exam_Percent': 'Full exam total (%)',
    }

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    def plot_calibration(correlation, efficiency_note):
        correlation_result = result[result['Correlation'].eq(correlation)]
        student_result = correlation_result[
            correlation_result['Rater Group'].eq('Students')
        ]
        expert_result = correlation_result[
            correlation_result['Rater Group'].eq(expert_group_name)
        ]
        fig, ax = plt.subplots(figsize=(10, 6))
        ax.plot(
            student_result['Panel Size'], student_result['Median Reliability'],
            color='#0072B2', linewidth=2, marker='o', label='Non-expert students',
        )
        ax.fill_between(
            student_result['Panel Size'], student_result['95% CI lower'],
            student_result['95% CI upper'], color='#0072B2', alpha=0.18,
        )
        ax.plot(
            expert_result['Panel Size'], expert_result['Median Reliability'],
            color='#D55E00', linewidth=2, linestyle='--', marker='s',
            label=f'Adult experts ({n_expert_recordings} recordings)',
        )
        ax.fill_between(
            expert_result['Panel Size'], expert_result['95% CI lower'],
            expert_result['95% CI upper'], color='#D55E00', alpha=0.18,
        )
        ax.axhline(0.80, color='#7F7F7F', linestyle='--', linewidth=1,
                   label='Acceptable reliability (0.80)')
        ax.axhline(0.90, color='#7F7F7F', linestyle='--', linewidth=1,
                   label='High precision (0.90)')
        ax.set_xlabel('Panel Size (m for students, k for experts)')
        y_label = (
            'Empirical Parallel-Form Reliability (r = ICC)'
            if correlation == 'Pearson'
            else 'Empirical Parallel-Form Reliability (Spearman ρ)'
        )
        ax.set_ylabel(y_label)
        ax.set_xlim(0, max(student_panel_sizes) + 3)
        ax.set_ylim(0.4, 1)
        ax.text(
            0.02, 0.03, efficiency_note, transform=ax.transAxes, fontsize=9,
            va='bottom',
            bbox={'facecolor': 'white', 'edgecolor': '#CCCCCC', 'alpha': 0.9},
        )
        ax.legend(loc='lower right')
        ax.set_title(f'{correlation} parallel-panel reliability by rater group')
        fig.tight_layout()
        suffix = '' if correlation == 'Pearson' else '_spearman'
        _save_figure(
            fig,
            output_dir / f'fig2_panel_size_calibration{suffix}.pdf',
            dpi=300, bbox_inches='tight',
        )
        plt.close(fig)

    fig, ax = plt.subplots(figsize=(10, 6))
    for domain, color in zip(DOMAINS, COLORS):
        subset = student_criterion_result[
            student_criterion_result['Criterion'].eq(domain)
        ]
        ax.plot(
            subset['Panel Size'], subset['Median Reliability'],
            color=color, linewidth=2, label=DOMAIN_LABELS[domain],
        )
        ax.fill_between(
            subset['Panel Size'], subset['95% CI lower'],
            subset['95% CI upper'], color=color, alpha=0.16,
        )
    ax.axhline(0.80, color='#7F7F7F', linestyle='--', linewidth=1,
               label='Acceptable reliability (0.80)')
    ax.axhline(0.90, color='#7F7F7F', linestyle='--', linewidth=1,
               label='High precision (0.90)')
    ax.set_xlabel('Student Panel Size (m)')
    ax.set_ylabel('Empirical Parallel-Form Reliability (r = ICC)')
    ax.set_xlim(0, max(student_panel_sizes) + 3)
    ax.set_ylim(0, 1)
    ax.set_title('Student parallel-panel reliability by rating criterion')
    ax.legend(loc='lower right')
    fig.tight_layout()
    _save_figure(
        fig,
        output_dir / 'fig2_student_criteria_panel_size.pdf',
        dpi=300, bbox_inches='tight',
    )
    plt.close(fig)

    fig, ax = plt.subplots(figsize=(13, 8))
    colors = plt.get_cmap('tab20')(np.linspace(0, 1, len(expert_measure_columns)))
    for measure, color in zip(expert_measure_columns, colors):
        subset = expert_criterion_result[
            expert_criterion_result['Measure'].eq(measure)
        ]
        is_total = measure in {
            'Expert_Task2_Global_Percent', 'Expert_Full_Exam_Percent'
        }
        ax.plot(
            subset['Panel Size'], subset['Median Reliability'],
            color=color, linewidth=2.8 if is_total else 1.5,
            linestyle='--' if is_total else '-',
            marker='o' if is_total else None,
            label=expert_criterion_labels[measure],
        )
        ax.fill_between(
            subset['Panel Size'], subset['95% CI lower'],
            subset['95% CI upper'], color=color, alpha=0.22 if is_total else 0.07,
        )
    ax.axhline(0.80, color='#7F7F7F', linestyle='--', linewidth=1,
               label='Acceptable reliability (0.80)')
    ax.axhline(0.90, color='#7F7F7F', linestyle=':', linewidth=1,
               label='High precision (0.90)')
    ax.set_xlabel('Expert Panel Size (k)')
    ax.set_ylabel('Empirical Parallel-Form Reliability (r = ICC)')
    ax.set_xticks(expert_panel_sizes)
    ax.set_ylim(0, 1)
    ax.set_title('Expert parallel-panel reliability by criterion')
    ax.legend(loc='center left', bbox_to_anchor=(1, 0.5), fontsize=8)
    fig.tight_layout()
    _save_figure(
        fig,
        output_dir / 'fig2_expert_criteria_panel_size.pdf',
        dpi=300, bbox_inches='tight',
    )
    plt.close(fig)

    for correlation in correlation_functions:
        correlation_result = result[result['Correlation'].eq(correlation)]
        expert_result = correlation_result[
            correlation_result['Rater Group'].eq(expert_group_name)
        ]
        expert_sensitivity_result = correlation_result[
            correlation_result['Rater Group'].eq(sensitivity_group_name)
        ]
        expert_median_comparison = expert_result.merge(
            expert_sensitivity_result, on='Panel Size',
            suffixes=('_all_recordings', '_shared_recordings'),
        )
        max_expert_median_difference = np.max(np.abs(
            expert_median_comparison['Median Reliability_all_recordings']
            - expert_median_comparison['Median Reliability_shared_recordings']
        ))
        print(
            f'{correlation}: maximum absolute difference between expert reliability '
            f'medians on all {n_expert_recordings} recordings and the '
            f'{len(shared_recordings)} shared recordings: {max_expert_median_difference:.3f}'
        )
        expert_k3 = expert_sensitivity_result.loc[
            expert_sensitivity_result['Panel Size'].eq(3), 'Median Reliability'
        ]
        student_shared_medians = {}
        if len(shared_recordings) >= 2 and min(
                map(len, shared_expert_by_recording)) >= 3:
            for panel_size in student_panel_sizes:
                samples_a = rng.integers(
                    student_matrix.shape[1], size=(n_sims, panel_size)
                )
                samples_b = rng.integers(
                    student_matrix.shape[1], size=(n_sims, panel_size)
                )
                panel_a = shared_student_matrix[:, samples_a].mean(axis=2).T
                panel_b = shared_student_matrix[:, samples_b].mean(axis=2).T
                shared_correlations = parallel_correlations(
                    panel_a, panel_b, correlation
                )
                student_shared_medians[panel_size] = np.nanmedian(shared_correlations)

            expert_k3_reliability = expert_k3.iloc[0]
            student_matching = [
                size for size, reliability in student_shared_medians.items()
                if reliability >= expert_k3_reliability
            ]
            efficiency_note = (
                f'On {len(shared_recordings)} shared recordings, k=3 experts: '
                f'median {correlation.lower()}={expert_k3_reliability:.2f}; '
            )
            if student_matching:
                matching_size = min(student_matching)
                efficiency_note += (
                    f'm={matching_size} students to match '
                    f'(ratio {matching_size / 3:.1f}:1)'
                )
            else:
                efficiency_note += 'no tested student size matches that reliability'
        else:
            efficiency_note = 'Rater efficiency comparison unavailable'
        plot_calibration(correlation, efficiency_note)

    return result


def _fit_lmm_variance_components(ratings, panel_name):
    import statsmodels.formula.api as smf

    data = ratings[['recording_id', 'rater_id', 'score']].copy()
    data['score'] = pd.to_numeric(data['score'], errors='raise')
    data = data.dropna(subset=['recording_id', 'rater_id', 'score'])
    if data.empty or not np.isfinite(data['score'].to_numpy(dtype=float)).all():
        raise ValueError(f'{panel_name} ratings must contain finite scores and IDs')
    if data['recording_id'].nunique() < 2 or data['rater_id'].nunique() < 2:
        raise ValueError(f'{panel_name} ratings need at least two recordings and raters')

    model = smf.mixedlm(
        'score ~ 1',
        data,
        groups=np.ones(len(data)),
        re_formula='0',
        vc_formula={
            'speaker': '0 + C(recording_id)',
            'rater': '0 + C(rater_id)',
        },
    )
    result = None
    fit_errors = []
    for optimizer in ('lbfgs', 'powell'):
        try:
            candidate = model.fit(reml=True, method=optimizer, disp=False)
            if candidate.converged:
                result = candidate
                break
            fit_errors.append(f'{optimizer} did not converge')
        except Exception as error:
            fit_errors.append(f'{optimizer}: {error}')
    if result is None:
        raise RuntimeError(
            f'{panel_name} REML mixed model failed to converge '
            f'({"; ".join(fit_errors)})'
        )

    variance_components = dict(zip(
        result.model.exog_vc.names, result.vcomp
    ))
    return {
        'sigma2_speaker': float(variance_components['speaker']),
        'sigma2_rater': float(variance_components['rater']),
        'sigma2_error': float(result.scale),
    }


def lmm_panel_icc_analysis(
        df_student_ratings, df_expert_ratings, df_parallel_panel_reliability,
        output_dir=Path('outputs')):
    required_columns = {
        'Correlation', 'Rater Group', 'Panel Size', 'Median Reliability',
        '95% CI lower', '95% CI upper',
    }
    if not required_columns.issubset(df_parallel_panel_reliability.columns):
        raise ValueError('Parallel-panel results are missing required reliability columns')

    student_ratings = df_student_ratings[
        ['Recording', 'Rater', 'Overall_Proficiency']
    ].rename(columns={
        'Recording': 'recording_id',
        'Rater': 'rater_id',
        'Overall_Proficiency': 'score',
    })
    expert_ratings = df_expert_ratings[
        ['Recording', 'expert id', 'Expert_Task2_Global_Percent']
    ].rename(columns={
        'Recording': 'recording_id',
        'expert id': 'rater_id',
        'Expert_Task2_Global_Percent': 'score',
    })
    expert_group = (
        f'Experts ({df_expert_ratings["Recording"].nunique()} recordings)'
    )
    panels = [
        ('Students', student_ratings),
        (expert_group, expert_ratings),
    ]

    component_rows = []
    comparison_frames = []
    for panel_name, ratings in panels:
        components = _fit_lmm_variance_components(ratings, panel_name)
        sigma2_speaker = components['sigma2_speaker']
        sigma2_rater = components['sigma2_rater']
        sigma2_error = components['sigma2_error']
        denominator = sigma2_speaker + sigma2_rater + sigma2_error
        icc21 = sigma2_speaker / denominator if denominator > 0 else np.nan
        component_rows.append({
            'Rater Group': panel_name,
            'sigma^2_speaker': sigma2_speaker,
            'sigma^2_rater': sigma2_rater,
            'sigma^2_error': sigma2_error,
            'ICC(2,1)': icc21,
        })

        empirical = df_parallel_panel_reliability.loc[
            df_parallel_panel_reliability['Correlation'].eq('Pearson')
            & df_parallel_panel_reliability['Rater Group'].eq(panel_name)
        ].copy()
        if empirical.empty or empirical['Median Reliability'].isna().any():
            raise ValueError(
                f'Pearson bootstrap results are missing or undefined for {panel_name}'
            )
        panel_sizes = pd.to_numeric(empirical['Panel Size'], errors='raise')
        if panel_sizes.le(0).any():
            raise ValueError('Panel sizes must be positive')
        empirical['LMM ICC(2,p)'] = sigma2_speaker / (
            sigma2_speaker
            + (sigma2_rater + sigma2_error) / panel_sizes.to_numpy(dtype=float)
        )
        empirical['Delta (bootstrap - LMM)'] = (
            empirical['Median Reliability'] - empirical['LMM ICC(2,p)']
        )
        comparison_frames.append(empirical[[
            'Rater Group', 'Panel Size', 'LMM ICC(2,p)', 'Median Reliability',
            '95% CI lower', '95% CI upper', 'Delta (bootstrap - LMM)',
        ]])

    df_components = pd.DataFrame(component_rows)
    df_comparison = pd.concat(comparison_frames, ignore_index=True).sort_values(
        ['Rater Group', 'Panel Size']
    )
    print('REML LMM variance components and single-rater reliability:')
    print(df_components.to_string(
        index=False, float_format=lambda value: f'{value:.4f}'
    ))
    print('\nEmpirical bootstrap vs. infinite-population LMM ICC(2,p):')
    print(df_comparison.to_string(
        index=False, float_format=lambda value: f'{value:.4f}'
    ))

    component_by_group = df_components.set_index('Rater Group')
    fig, axes = plt.subplots(1, 2, figsize=(12, 5.5), sharey=True)
    for ax, (panel_name, _) in zip(axes, panels):
        empirical = df_comparison.loc[
            df_comparison['Rater Group'].eq(panel_name)
        ].sort_values('Panel Size')
        panel_sizes = empirical['Panel Size'].to_numpy(dtype=int)
        components = component_by_group.loc[panel_name]
        theory_sizes = np.arange(1, panel_sizes.max() + 1)
        theoretical = components['sigma^2_speaker'] / (
            components['sigma^2_speaker']
            + (
                components['sigma^2_rater']
                + components['sigma^2_error']
            ) / theory_sizes
        )
        ax.plot(
            theory_sizes, theoretical, color='#D55E00', linewidth=2.2,
            label='REML LMM theoretical ICC(2,p)',
        )
        ax.plot(
            panel_sizes, empirical['Median Reliability'], color='#0072B2',
            linestyle='--', marker='o', linewidth=1.8,
            label='Empirical bootstrap median',
        )
        ax.fill_between(
            panel_sizes, empirical['95% CI lower'], empirical['95% CI upper'],
            color='#0072B2', alpha=0.16, label='Empirical 95% bootstrap CI',
        )
        ax.axhline(
            0.80, color='#7F7F7F', linestyle=':', linewidth=1,
            label='ICC = 0.80',
        )
        ax.axhline(
            0.90, color='#009E73', linestyle=':', linewidth=1,
            label='ICC = 0.90',
        )
        ax.set_title(panel_name)
        ax.set_xlabel('Panel size (p)')
        ax.set_xlim(0, panel_sizes.max() + 1)
        ax.set_ylim(0, 1)
        ax.set_xticks(panel_sizes)
        ax.grid(axis='y', alpha=0.2)
        ax.legend(fontsize=8, loc='lower right')
    axes[0].set_ylabel('Reliability')
    fig.suptitle('Empirical and LMM theoretical parallel-panel reliability')
    fig.text(
        0.5, 0.015,
        'LMM projects infinite-population reliability without finite-pool '
        'rater collision.',
        ha='center', fontsize=9,
    )
    fig.tight_layout(rect=(0, 0.05, 1, 0.94))
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    _save_figure(
        fig, output_dir / 'fig_lmm_unbiased_icc.pdf',
        dpi=300, bbox_inches='tight',
    )
    plt.close(fig)
    return df_components, df_comparison


def parallel_panel_icc_validation(
        df_student_ratings, df_parallel_panel_reliability,
        output_dir=Path('outputs'), panel_sizes=None,
        df_lmm_variance_components=None):
    if panel_sizes is None:
        panel_sizes = [5, 10, 15, 20, 25, 30, 40, 50, 60, 75, 90]
    panel_sizes = list(panel_sizes)
    if (
        not panel_sizes
        or len(set(panel_sizes)) != len(panel_sizes)
        or any(
            not isinstance(size, (int, np.integer)) or size < 1
            for size in panel_sizes
        )
    ):
        raise ValueError('Panel sizes must be unique positive integers')
    required_columns = {
        'Correlation', 'Rater Group', 'Panel Size', 'Median Reliability',
        '95% CI lower', '95% CI upper',
    }
    if not required_columns.issubset(df_parallel_panel_reliability.columns):
        raise ValueError('Parallel-panel results are missing required reliability columns')

    df_validation = (
        df_parallel_panel_reliability.loc[
            df_parallel_panel_reliability['Correlation'].eq('Pearson')
            & df_parallel_panel_reliability['Rater Group'].eq('Students')
            & df_parallel_panel_reliability['Panel Size'].isin(panel_sizes)
        ]
        .set_index('Panel Size')
        .reindex(panel_sizes)
    )
    if df_validation['Median Reliability'].isna().any():
        raise ValueError('The empirical student bootstrap is missing a requested panel size')

    student_matrix = (
        df_student_ratings
        .pivot(index='Recording', columns='Rater', values='Overall_Proficiency')
        .sort_index()
        .to_numpy(dtype=float)
    )
    if student_matrix.shape != (8, 90) or not np.isfinite(student_matrix).all():
        raise ValueError(
            'ICC validation requires the complete 90-student by 8-recording matrix'
        )

    n_recordings, n_students = student_matrix.shape
    grand_mean = student_matrix.mean()
    ms_speaker = n_students * np.square(
        student_matrix.mean(axis=1) - grand_mean
    ).sum() / (n_recordings - 1)
    ms_rater = n_recordings * np.square(
        student_matrix.mean(axis=0) - grand_mean
    ).sum() / (n_students - 1)
    residuals = (
        student_matrix
        - student_matrix.mean(axis=1, keepdims=True)
        - student_matrix.mean(axis=0, keepdims=True)
        + grand_mean
    )
    ms_error = np.square(residuals).sum() / ((n_recordings - 1) * (n_students - 1))
    sigma2_speaker = (ms_speaker - ms_error) / n_students
    sigma2_rater = (ms_rater - ms_error) / n_recordings
    sigma2_error = ms_error
    icc21_anova, _ = compute_icc(student_matrix)
    icc21_from_components = sigma2_speaker / (
        sigma2_speaker + sigma2_rater + sigma2_error
    )
    if not np.isclose(icc21_anova, icc21_from_components):
        raise ValueError('Variance-component ICC(2,1) does not match compute_icc')

    panel_size_values = np.asarray(panel_sizes, dtype=int)
    df_validation['ICC_anova'] = (
        panel_size_values * icc21_anova
        / (1 + (panel_size_values - 1) * icc21_anova)
    )
    if df_lmm_variance_components is None:
        student_ratings = df_student_ratings[
            ['Recording', 'Rater', 'Overall_Proficiency']
        ].rename(columns={
            'Recording': 'recording_id',
            'Rater': 'rater_id',
            'Overall_Proficiency': 'score',
        })
        lmm_components = _fit_lmm_variance_components(student_ratings, 'Students')
    else:
        student_components = df_lmm_variance_components.loc[
            df_lmm_variance_components['Rater Group'].eq('Students')
        ]
        if len(student_components) != 1:
            raise ValueError('Expected exactly one student REML variance-component row')
        student_components = student_components.iloc[0]
        lmm_components = {
            'sigma2_speaker': student_components['sigma^2_speaker'],
            'sigma2_rater': student_components['sigma^2_rater'],
            'sigma2_error': student_components['sigma^2_error'],
        }
    sigma2_lmm_speaker = float(lmm_components['sigma2_speaker'])
    sigma2_lmm_rater = float(lmm_components['sigma2_rater'])
    sigma2_lmm_error = float(lmm_components['sigma2_error'])
    lmm_variances = np.array([
        sigma2_lmm_speaker, sigma2_lmm_rater, sigma2_lmm_error
    ])
    lmm_denominator = (
        sigma2_lmm_speaker
        + (sigma2_lmm_rater + sigma2_lmm_error) / panel_size_values
    )
    if (
        not np.isfinite(lmm_variances).all()
        or np.any(lmm_variances < 0)
        or np.any(lmm_denominator <= 0)
    ):
        raise ValueError('REML variance components must yield positive ICC denominators')
    df_validation['ICC_lmm'] = sigma2_lmm_speaker / lmm_denominator
    df_validation['Delta_emp_ANOVA'] = (
        df_validation['Median Reliability'] - df_validation['ICC_anova']
    )
    df_validation['Delta_lmm_ANOVA'] = (
        df_validation['ICC_lmm'] - df_validation['ICC_anova']
    )
    summary = pd.DataFrame([
        {
            'Comparison': 'Empirical - ANOVA',
            'MAE': df_validation['Delta_emp_ANOVA'].abs().mean(),
            'Max |Delta|': df_validation['Delta_emp_ANOVA'].abs().max(),
        },
        {
            'Comparison': 'LMM - ANOVA',
            'MAE': df_validation['Delta_lmm_ANOVA'].abs().mean(),
            'Max |Delta|': df_validation['Delta_lmm_ANOVA'].abs().max(),
        },
    ])
    mae_emp, max_delta_emp = summary.iloc[0][['MAE', 'Max |Delta|']]
    mae_lmm, max_delta_lmm = summary.iloc[1][['MAE', 'Max |Delta|']]
    print('Theoretical ANOVA variance components (single-rater):')
    print(pd.Series({
        'sigma^2_speaker': sigma2_speaker,
        'sigma^2_rater': sigma2_rater,
        'sigma^2_error': sigma2_error,
        'ICC(2,1)': icc21_anova,
    }).to_string(float_format=lambda value: f'{value:.4f}'))
    print('\nREML LMM variance components:')
    print(pd.Series({
        'sigma^2_speaker': sigma2_lmm_speaker,
        'sigma^2_rater': sigma2_lmm_rater,
        'sigma^2_error': sigma2_lmm_error,
    }).to_string(float_format=lambda value: f'{value:.4f}'))
    print('\nThree-method ICC comparison by student panel size:')
    print(df_validation[[
        'ICC_anova', 'ICC_lmm', 'Median Reliability', '95% CI lower',
        '95% CI upper', 'Delta_emp_ANOVA', 'Delta_lmm_ANOVA',
    ]].rename(columns={
        'ICC_anova': 'ICC_anova(2,m)',
        'ICC_lmm': 'ICC_lmm(2,m)',
        'Median Reliability': 'ICC_emp(m)',
        'Delta_emp_ANOVA': 'Delta(emp-ANOVA)',
        'Delta_lmm_ANOVA': 'Delta(LMM-ANOVA)',
    }).to_string(float_format=lambda value: f'{value:.4f}'))
    print('\nResidual-delta summary:')
    print(summary.to_string(index=False, float_format=lambda value: f'{value:.4f}'))

    fig, ax1 = plt.subplots(figsize=(10, 6))
    ax2 = ax1.twinx()
    empirical = df_validation['Median Reliability'].to_numpy(dtype=float)
    ci_lower = df_validation['95% CI lower'].to_numpy(dtype=float)
    ci_upper = df_validation['95% CI upper'].to_numpy(dtype=float)
    anova = df_validation['ICC_anova'].to_numpy(dtype=float)
    lmm = df_validation['ICC_lmm'].to_numpy(dtype=float)
    delta_emp_anova = df_validation['Delta_emp_ANOVA'].to_numpy(dtype=float)
    delta_lmm_anova = df_validation['Delta_lmm_ANOVA'].to_numpy(dtype=float)
    ax1.plot(
        panel_size_values, anova, color='#D55E00', linewidth=2.2,
        linestyle='-', label='Theoretical ANOVA ICC(2,m)',
    )
    ax1.plot(
        panel_size_values, lmm, color='#009E73', linewidth=2.0,
        linestyle=':', label='Theoretical LMM ICC(2,m)',
    )
    ax1.plot(
        panel_size_values, empirical, color='#0072B2', linewidth=1.8,
        linestyle='--', marker='o', label='Empirical bootstrap median',
    )
    ax1.fill_between(
        panel_size_values, ci_lower, ci_upper, color='#0072B2', alpha=0.16,
        label='Empirical 95% bootstrap CI',
    )
    ax1.axhline(0.80, color='#7F7F7F', linestyle=':', linewidth=1, label='ICC = 0.80')
    ax1.axhline(0.90, color='#666666', linestyle=':', linewidth=1, label='ICC = 0.90')
    ax2.axhline(
        0, color='#7F7F7F', linestyle='--', linewidth=1,
        label='Zero residual difference',
    )
    ax2.plot(
        panel_size_values, delta_emp_anova, color='#CC79A7', linestyle='-.',
        marker='D', markersize=4, linewidth=1.5,
        label='Delta (empirical - ANOVA)',
    )
    ax2.plot(
        panel_size_values, delta_lmm_anova, color='#E69F00', linestyle=':',
        linewidth=1.8, label='Delta (LMM - ANOVA)',
    )
    ax1.set_ylabel('Inter-Rater Reliability / ICC')
    ax2.set_ylabel('Delta (Residual Difference)')
    ax1.set_xlabel('Student Panel Size (m)')
    ax1.set_ylim(0.60, 1.00)
    x_padding = max(1, (panel_size_values.max() - panel_size_values.min()) * 0.04)
    ax1.set_xlim(panel_size_values.min() - x_padding, panel_size_values.max() + x_padding)
    ax1.set_xticks(panel_size_values)
    delta_min = min(0, float(delta_emp_anova.min()), float(delta_lmm_anova.min()))
    delta_max = max(0, float(delta_emp_anova.max()), float(delta_lmm_anova.max()))
    delta_padding = max(0.01, (delta_max - delta_min) * 0.08)
    ax2.set_ylim(delta_min - delta_padding, delta_max + delta_padding)
    ax1.set_title('Empirical, ANOVA, and LMM parallel-panel ICC validation')
    handles, labels = ax1.get_legend_handles_labels()
    delta_handles, delta_labels = ax2.get_legend_handles_labels()
    ax1.legend(
        handles + delta_handles, labels + delta_labels,
        loc='lower right', ncol=2, fontsize=8,
    )
    ax1.text(
        0.02, 0.04,
        f'Emp vs. ANOVA: MAE = {mae_emp:.4f}, Max |Δ| = {max_delta_emp:.4f}\n'
        f'LMM vs. ANOVA: MAE = {mae_lmm:.4f}, Max |Δ| = {max_delta_lmm:.4f}',
        transform=ax1.transAxes, ha='left', va='bottom',
        bbox={'facecolor': 'white', 'edgecolor': '#CCCCCC', 'alpha': 0.9},
    )
    fig.tight_layout()
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    _save_figure(
        fig, output_dir / 'icc_empirical_anova_validation.pdf',
        bbox_inches='tight',
    )
    plt.close(fig)
    return df_validation


def mfrm_analysis(df_ratings, output_dir=Path('outputs')):
    data = df_ratings[['Rater', 'Recording', 'Overall_Proficiency']].dropna().copy()
    data['y_norm'] = (data['Overall_Proficiency'] - 1) / 9
    raters = data['Rater'].unique()
    recordings = data['Recording'].unique()
    rater_index = {rater: index for index, rater in enumerate(raters)}
    recording_index = {recording: index for index, recording in enumerate(recordings)}
    severity = np.zeros(len(raters))
    ability = np.zeros(len(recordings))
    for _ in range(50):
        for recording, index in recording_index.items():
            subset = data[data['Recording'].eq(recording)]
            indices = subset['Rater'].map(rater_index).to_numpy()
            expected = 1 / (1 + np.exp(severity[indices] - ability[index]))
            ability[index] += np.mean(subset['y_norm'] - expected)
        for rater, index in rater_index.items():
            subset = data[data['Rater'].eq(rater)]
            indices = subset['Recording'].map(recording_index).to_numpy()
            expected = 1 / (1 + np.exp(severity[index] - ability[indices]))
            severity[index] += np.mean(expected - subset['y_norm'])
    severity -= severity.mean()
    infit = []
    for rater, index in rater_index.items():
        subset = data[data['Rater'].eq(rater)]
        indices = subset['Recording'].map(recording_index).to_numpy()
        expected = 1 / (1 + np.exp(severity[index] - ability[indices]))
        variance = expected * (1 - expected)
        residual_sq = (subset['y_norm'].to_numpy() - expected) ** 2
        infit.append(residual_sq.sum() / variance.sum() if variance.sum() else 1)
    result = pd.DataFrame({
        'Rater': raters, 'Rater_Severity_Logits': severity, 'Infit_MnSq': infit,
    })
    erratic = result[result['Infit_MnSq'] > 1.5]
    halo = result[result['Infit_MnSq'] < 0.5]
    print('MFRM rater calibration:')
    print(f'Raters calibrated: {len(result)}; erratic: {len(erratic)}; halo-effect: {len(halo)}')
    print(result.sort_values('Rater_Severity_Logits', ascending=False).head(5).to_string(index=False))

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(14, 5))
    ax1.hist(result['Rater_Severity_Logits'], bins=20, color=COLORS[0], edgecolor='white')
    ax1.set_title('Distribution of rater severity')
    ax1.set_xlabel('Severity logits (higher = stricter)')
    ax1.set_ylabel('Number of raters')
    ax2.scatter(result['Rater_Severity_Logits'], result['Infit_MnSq'], color='#222222', alpha=0.7)
    ax2.axhline(1.5, color='#D55E00', linestyle='--', label='Erratic cutoff (>1.5)')
    ax2.axhline(0.5, color='#E69F00', linestyle='--', label='Halo cutoff (<0.5)')
    ax2.axhline(1, color='#7F7F7F', linestyle=':')
    ax2.set_title('Rater fit diagnostics')
    ax2.set_xlabel('Severity logits')
    ax2.set_ylabel('Infit mean-square')
    ax2.legend()
    fig.tight_layout()
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    _save_figure(fig, output_dir / 'fig3_mfrm_rater_calibration.pdf', dpi=150, bbox_inches='tight')
    plt.close(fig)
    return result


def scale_equating_analysis(df_ratings, output_dir=Path('outputs')):
    grouped = df_ratings.groupby('Recording').agg({
        'Overall_Proficiency': 'mean',
        'Comprehensibility': 'mean',
        'Foreign_Accent': 'mean',
        'Adult_Score': 'first',
    }).reset_index()
    grouped = grouped.dropna(subset=['Adult_Score']).copy()
    if len(grouped) < 2:
        raise ValueError('Scale equating requires at least two recordings with expert scores')
    grouped['Student_Prof_Pct'] = (grouped['Overall_Proficiency'] - 1) / 9 * 100
    grouped['Diff_Adult_minus_Student'] = grouped['Adult_Score'] - grouped['Student_Prof_Pct']
    grouped['Mean_Score'] = (grouped['Adult_Score'] + grouped['Student_Prof_Pct']) / 2
    bias = grouped['Diff_Adult_minus_Student'].mean()
    sd_diff = grouped['Diff_Adult_minus_Student'].std(ddof=0)
    upper, lower = bias + 1.96 * sd_diff, bias - 1.96 * sd_diff
    slope, intercept, r_value, p_value, _ = stats.linregress(
        grouped['Overall_Proficiency'], grouped['Adult_Score']
    )
    cutoff_student = (60 - intercept) / slope
    print(f'Pearson r = {r_value:.3f} (p = {p_value:.4f})')
    print(f'Adult score (%) = {slope:.2f} × Student score + {intercept:.2f}')
    print(f'Bland–Altman bias = {bias:.2f}%; 95% limits = [{lower:.2f}%, {upper:.2f}%]')
    print(f'CCE A2 60% threshold maps to student score {cutoff_student:.2f}/10')

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(14, 5))
    ax1.scatter(grouped['Overall_Proficiency'], grouped['Adult_Score'],
                color=COLORS[0], s=70, zorder=3)
    x_values = np.linspace(grouped['Overall_Proficiency'].min(),
                           grouped['Overall_Proficiency'].max(), 100)
    ax1.plot(x_values, slope * x_values + intercept, color=COLORS[0],
             label=f'Linear fit (r = {r_value:.2f})')
    ax1.axhline(60, color='#D55E00', linestyle='--', label='CCE A2 threshold (60%)')
    ax1.axvline(cutoff_student, color='#E69F00', linestyle=':',
                label=f'Student cutoff ({cutoff_student:.2f}/10)')
    for _, row in grouped.iterrows():
        ax1.annotate(str(row['Recording']), (row['Overall_Proficiency'], row['Adult_Score']),
                     xytext=(5, 5), textcoords='offset points', fontsize=8)
    ax1.set_xlabel('Student proficiency rating (1–10)')
    ax1.set_ylabel('Adult expert assessment (0–100%)')
    ax1.legend(loc='upper left')
    ax2.scatter(grouped['Mean_Score'], grouped['Diff_Adult_minus_Student'],
                color='#222222', s=60)
    ax2.axhline(bias, color='#D55E00', linewidth=2, label=f'Mean bias ({bias:.1f}%)')
    ax2.axhline(upper, color='#7F7F7F', linestyle='--', label=f'+1.96 SD ({upper:.1f}%)')
    ax2.axhline(lower, color='#7F7F7F', linestyle='--', label=f'-1.96 SD ({lower:.1f}%)')
    for _, row in grouped.iterrows():
        ax2.annotate(str(row['Recording']), (row['Mean_Score'], row['Diff_Adult_minus_Student']),
                     xytext=(5, 5), textcoords='offset points', fontsize=8)
    ax2.set_xlabel('Mean of adult and student rescaled scores (%)')
    ax2.set_ylabel('Difference (adult % - student %)')
    ax2.legend(loc='upper right')
    fig.tight_layout()
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    _save_figure(fig, output_dir / 'fig4_scale_equating_bland_altman.pdf', dpi=150, bbox_inches='tight')
    plt.close(fig)
    return grouped
