from itertools import combinations
from pathlib import Path
import re
import sys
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
        ('Global', 'Pronunciation'),
        ('Global', 'Cohesion'),
    ]
]
EXPERT_CRITERION_MAX = dict(zip(
    EXPERT_CRITERIA, [2, 2, 2, 2, 1, 2, 1, 1, 2, 2, 2, 1, 2, 1]
))
EXPERT_SCORE_CRITERIA = [
    EXPERT_CRITERIA[index - 1] for index in [4, 5, 8, 9, 10, 11, 12, 13, 14]
]
EXPERT_CRITERION_SCOPE = {c: c.split(':', 1)[0] for c in EXPERT_CRITERIA}
EXPERT_TASK_CRITERIA = [c for c in EXPERT_CRITERIA if not c.startswith('Global:')]
EXPERT_GLOBAL_CRITERIA = [c for c in EXPERT_CRITERIA if c.startswith('Global:')]
EXPERT_TASK2_ONLY_CRITERIA = [c for c in EXPERT_CRITERIA if c.startswith('Task2:')]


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
    df_ratings.attrs['recording_order'] = recording_ids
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
    task_only_maximum = sum(EXPERT_CRITERION_MAX[criterion] for criterion in EXPERT_TASK_CRITERIA)
    global_only_maximum = sum(EXPERT_CRITERION_MAX[criterion] for criterion in EXPERT_GLOBAL_CRITERIA)
    task2_only_maximum = sum(EXPERT_CRITERION_MAX[criterion] for criterion in EXPERT_TASK2_ONLY_CRITERIA)
    expert_data['Expert_Task2_Global_Total'] = expert_data[EXPERT_SCORE_CRITERIA].sum(axis=1)
    expert_data['Expert_Full_Exam_Total'] = expert_data[criteria].sum(axis=1)
    expert_data['Expert_Task2_Global_Percent'] = (
        expert_data['Expert_Task2_Global_Total'] / expert_maximum * 100
    )
    expert_data['Expert_Full_Exam_Percent'] = (
        expert_data['Expert_Full_Exam_Total'] / full_exam_maximum * 100
    )
    expert_data['Expert_Task_Only_Percent'] = (
        expert_data[EXPERT_TASK_CRITERIA].sum(axis=1) / task_only_maximum * 100
    )
    expert_data['Expert_Global_Only_Percent'] = (
        expert_data[EXPERT_GLOBAL_CRITERIA].sum(axis=1) / global_only_maximum * 100
    )
    expert_data['Expert_Task2_Only_Percent'] = (
        expert_data[EXPERT_TASK2_ONLY_CRITERIA].sum(axis=1) / task2_only_maximum * 100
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
    df_ratings.attrs['recording_order'] = df_student_ratings.attrs.get('recording_order')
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


def build_recording_label_map(df_student_ratings, df_expert_ratings):
    """Map real recording identifiers and keys to anonymized labels R1..R18."""
    student_order = df_student_ratings.attrs.get('recording_order')
    if not student_order:
        student_order = df_student_ratings['Recording'].drop_duplicates().tolist()
    label_map = {}
    for index, recording in enumerate(student_order, start=1):
        label = f'R{index}'
        label_map[recording] = label
        key = recording_key(recording)
        if key:
            label_map[key] = label
    next_index = len(student_order) + 1
    expert_keys = sorted(df_expert_ratings['Recording_Key'].dropna().unique().tolist())
    for key in expert_keys:
        if key not in label_map:
            label = f'R{next_index}'
            label_map[key] = label
            next_index += 1
    for row in df_expert_ratings[['Recording_Key', 'session id', 'Recording']].drop_duplicates().itertuples(index=False):
        label = label_map.get(row.Recording_Key)
        if label:
            label_map[row._1] = label
            label_map[row.Recording] = label
    return label_map


def format_recording_label(recording, label_map=None):
    """Return anonymized recording label when label_map is supplied."""
    if not label_map:
        return str(recording)
    if recording in label_map:
        return label_map[recording]
    key = recording_key(recording)
    return label_map.get(key, str(recording))


def screening_and_profiles(df_ratings, adult_scores, output_dir=Path('outputs'), label_map=None):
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
    df_table1_display = df_table1.copy()
    df_table1_display.index = [format_recording_label(r, label_map) for r in df_table1_display.index]
    df_profiles_display = df_recording_profiles.copy()
    df_profiles_display['Recording'] = df_profiles_display['Recording'].map(
        lambda r: format_recording_label(r, label_map)
    )
    print('\nTable 1: Recording overview (expert percentages with and without Task 1/3):')
    print(df_table1_display.to_string(float_format=lambda x: f'{x:.2f}'))
    print('\nRecording-level profiles (expert percentages with and without Task 1/3):')
    print(df_profiles_display.to_string(index=False, float_format=lambda x: f'{x:.2f}'))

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
        ax.set_yticks(positions, [format_recording_label(recording, label_map) for recording in ordering])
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
    df_expert_ratings, df_student_ratings, output_dir=Path('outputs'), label_map=None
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
            'Recording': format_recording_label(recording_key_value, label_map) if label_map else group['Recording'].iloc[0],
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


def criterion_alignment(df_ratings, adult_scores, n_boot=2000, output_dir=Path('outputs'), label_map=None):
    means = df_ratings.groupby('Recording')[DOMAINS].mean()
    means['Adult expert'] = means.index.map(adult_scores)
    ranks = means[DOMAINS].rank(ascending=False, method='average')
    df_rank_divergence = pd.DataFrame({
        'Recording': [format_recording_label(r, label_map) for r in ranks.index],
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

    within_rows = []
    within_pairs = [
        ('Comprehensibility', 'Foreign_Accent', 'Comp–Accent'),
        ('Comprehensibility', 'Overall_Proficiency', 'Comp–Overall'),
        ('Foreign_Accent', 'Overall_Proficiency', 'Accent–Overall'),
    ]
    rec_labels_sorted = sorted(
        df_ratings['Recording'].unique(),
        key=lambda rec: _label_sort_key(format_recording_label(rec, label_map)),
    )
    for rec in rec_labels_sorted:
        rec_df = df_ratings[df_ratings['Recording'].eq(rec)]
        wrow = {'Recording': format_recording_label(rec, label_map)}
        for left, right, short in within_pairs:
            sub = rec_df[[left, right]].dropna()
            x_w = sub[left].to_numpy(dtype=float)
            y_w = sub[right].to_numpy(dtype=float)
            if len(sub) >= 2 and np.std(x_w) > 0 and np.std(y_w) > 0:
                wrow[f'{short} r'] = float(stats.pearsonr(x_w, y_w).statistic)
                wrow[f'{short} rho'] = float(stats.spearmanr(x_w, y_w).statistic)
            else:
                wrow[f'{short} r'] = np.nan
                wrow[f'{short} rho'] = np.nan
        within_rows.append(wrow)
    df_within = pd.DataFrame(within_rows)
    stat_cols = [col for col in df_within.columns if col != 'Recording']
    mean_row = {'Recording': 'Mean'}
    range_row = {'Recording': 'Min–Max'}
    for col in stat_cols:
        mean_row[col] = float(df_within[col].mean())
        range_row[col] = f'{df_within[col].min():.3f}–{df_within[col].max():.3f}'
    df_within_display = df_within.copy()
    for col in stat_cols:
        df_within_display[col] = df_within_display[col].map(lambda v: f'{v:.3f}' if np.isfinite(v) else 'NaN')
    mean_display = {'Recording': 'Mean', **{col: f'{mean_row[col]:.3f}' for col in stat_cols}}
    df_within_display = pd.concat(
        [df_within_display, pd.DataFrame([mean_display, range_row])], ignore_index=True
    )
    print('\nWithin-recording student correlations across R1–R8 (N = 90 raters per recording):')
    print(df_within_display.to_string(index=False))

    model_rows = []
    nested_rows = []
    try:
        import statsmodels.formula.api as smf

        model_data = df_ratings[['Rater', 'Recording', 'Overall_Proficiency',
                                 'Comprehensibility', 'Foreign_Accent']].dropna().copy()
        for column in ['Overall_Proficiency', 'Comprehensibility', 'Foreign_Accent']:
            sd = model_data[column].std(ddof=0)
            model_data[f'z_{column}'] = (
                (model_data[column] - model_data[column].mean()) / sd if sd else 0
            )
        vc_spec = {
            'Rater': '0 + C(Rater)',
            'Recording': '0 + C(Recording)',
        }
        model = smf.mixedlm(
            'z_Overall_Proficiency ~ z_Comprehensibility + z_Foreign_Accent',
            model_data, groups=np.ones(len(model_data)), re_formula='0',
            vc_formula=vc_spec,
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

        def _marginal_r2(fit):
            fe_var = float(np.var(np.asarray(fit.model.exog @ fit.fe_params, dtype=float), ddof=0))
            vc_sum = float(np.sum(fit.vcomp)) if hasattr(fit, 'vcomp') and len(fit.vcomp) else 0.0
            total_var = fe_var + vc_sum + float(fit.scale)
            return fe_var / total_var if total_var > 0 else np.nan

        nested_specs = [
            ('Comprehensibility only', 'z_Overall_Proficiency ~ z_Comprehensibility', None),
            ('Foreign accent only', 'z_Overall_Proficiency ~ z_Foreign_Accent', None),
            ('Both predictors (joint)', 'z_Overall_Proficiency ~ z_Comprehensibility + z_Foreign_Accent', model),
        ]
        for label, formula, prefit in nested_specs:
            try:
                fit = prefit if prefit is not None else smf.mixedlm(
                    formula, model_data, groups=np.ones(len(model_data)),
                    re_formula='0', vc_formula=vc_spec,
                ).fit(reml=False, method='lbfgs')
                nested_rows.append({
                    'Model': label,
                    'beta Comp': float(fit.fe_params.get('z_Comprehensibility', np.nan)),
                    'beta Accent': float(fit.fe_params.get('z_Foreign_Accent', np.nan)),
                    'Marginal R2 (fixed)': _marginal_r2(fit),
                    'Log-likelihood': float(fit.llf),
                    'AIC': float(fit.aic),
                })
            except Exception as nested_err:
                print(f'\nNested mixed-effects model ({label}) failed to fit: {nested_err}')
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
    print('\nTable 3: Recording-level correlations and standardized mixed-model estimates')
    print(df_table3.to_string(index=False, float_format=lambda x: f'{x:.3f}'))
    if nested_rows:
        df_nested = pd.DataFrame(nested_rows)
        print('\nNested mixed-effects model comparison (predicting z_Overall_Proficiency):')
        print(df_nested.to_string(index=False, float_format=lambda x: f'{x:.3f}'))

    standardized = (means - means.mean()) / means.std(ddof=0).replace(0, np.nan)
    plot_order = ['Foreign_Accent', 'Comprehensibility', 'Overall_Proficiency', 'Adult expert']
    fig, ax = plt.subplots(figsize=(9, 6))
    x_positions = np.arange(len(plot_order))
    for recording, row in standardized.iterrows():
        ax.plot(x_positions, row[plot_order].to_numpy(dtype=float), marker='o', alpha=0.8,
                label=format_recording_label(recording, label_map))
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


def reliability_analysis(df_ratings, n_boot=2000, seed=42, print_results=True):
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
    if print_results:
        print('Inter-rater reliability (95% intervals resample raters, not recordings):')
        print(result.to_string(index=False))
    return result


def expert_reliability_analysis(
    df_expert_ratings, n_boot=2000, seed=42, print_results=True
):
    """Summarize expert agreement for rubric criteria and holistic scores."""
    rng = np.random.default_rng(seed)
    measures = [
        (criterion, criterion, EXPERT_CRITERION_MAX[criterion])
        for criterion in EXPERT_CRITERIA
    ] + [
        ('Task 2 + Global total (%)', 'Expert_Task2_Global_Percent', 100),
        ('Full exam total (%)', 'Expert_Full_Exam_Percent', 100),
    ]
    rows = []
    for label, column, score_range in measures:
        matrix = df_expert_ratings.pivot_table(
            index='Recording_Key', columns='expert id', values=column
        ).to_numpy(dtype=float)
        values = matrix[np.isfinite(matrix)]
        pairwise_differences = [
            abs(left - right)
            for ratings in matrix
            for left, right in combinations(ratings[np.isfinite(ratings)], 2)
        ]
        alpha_samples = []
        for _ in range(n_boot):
            sampled = rng.integers(0, matrix.shape[1], size=matrix.shape[1])
            alpha_samples.append(krippendorff_alpha_ordinal(matrix[:, sampled]))
        finite_alpha_samples = np.asarray(alpha_samples, dtype=float)
        finite_alpha_samples = finite_alpha_samples[np.isfinite(finite_alpha_samples)]
        alpha_ci = (
            np.percentile(finite_alpha_samples, [2.5, 97.5])
            if finite_alpha_samples.size
            else (np.nan, np.nan)
        )

        ratings = df_expert_ratings[
            ['Recording_Key', 'expert id', column]
        ].rename(columns={
            'Recording_Key': 'recording_id',
            'expert id': 'rater_id',
            column: 'score',
        })
        if np.unique(values).size < 2:
            components = None
            fit_status = 'constant scores; ICC undefined'
        else:
            try:
                components = _fit_lmm_variance_components(
                    ratings, f'Expert {label}', verbose=False
                )
                fit_status = 'fitted'
            except (RuntimeError, ValueError) as error:
                components = None
                fit_status = f'REML failed: {error}'

        if components is None:
            icc21 = icc31 = icc25 = icc35 = np.nan
        else:
            speaker = components['sigma2_speaker']
            rater = components['sigma2_rater']
            error = components['sigma2_error']
            icc21_denominator = speaker + rater + error
            icc31_denominator = speaker + error
            icc25_denominator = speaker + (rater + error) / 5
            icc35_denominator = speaker + error / 5
            icc21 = speaker / icc21_denominator if icc21_denominator > 0 else np.nan
            icc31 = speaker / icc31_denominator if icc31_denominator > 0 else np.nan
            icc25 = speaker / icc25_denominator if icc25_denominator > 0 else np.nan
            icc35 = speaker / icc35_denominator if icc35_denominator > 0 else np.nan

        rows.append({
            'Measure': label,
            'Possible range': score_range,
            'Mean': float(values.mean()) if values.size else np.nan,
            'Variance': float(values.var(ddof=1)) if values.size > 1 else np.nan,
            'Mean pairwise absolute difference (MAD)': (
                float(np.mean(pairwise_differences))
                if pairwise_differences else np.nan
            ),
            'MAD / range': (
                float(np.mean(pairwise_differences) / score_range)
                if pairwise_differences and score_range > 0 else np.nan
            ),
            'Exact agreement (%)': pairwise_exact_agreement(matrix) * 100,
            'Krippendorff alpha [95% rater-bootstrap CI]': (
                f'{krippendorff_alpha_ordinal(matrix):.3f} '
                f'[{alpha_ci[0]:.3f}, {alpha_ci[1]:.3f}]'
            ),
            'ICC(2,1) [REML]': icc21,
            'ICC(3,1) [REML]': icc31,
            'ICC(2,5) [REML]': icc25,
            'ICC(3,5) [REML]': icc35,
            'ICC fit status': fit_status,
        })

    result = pd.DataFrame(rows)
    if print_results:
        print(
            'Expert inter-rater agreement (pairwise statistics use raters sharing '
            'each recording; ICCs use REML for the incomplete design):'
        )
        print(result.to_string(index=False, float_format=lambda value: f'{value:.3f}'))
    return result


def agreement_comparison_analysis(
    df_student_ratings, df_expert_ratings, n_boot=2000, seed=42
):
    """Return one comparable Step 3 agreement table for students and experts."""
    student_reliability = reliability_analysis(
        df_student_ratings, n_boot=n_boot, seed=seed, print_results=False
    ).set_index('Criterion')
    expert_reliability = expert_reliability_analysis(
        df_expert_ratings, n_boot=n_boot, seed=seed, print_results=False
    )
    rows = []
    for domain in DOMAINS:
        matrix = df_student_ratings.pivot(
            index='Recording', columns='Rater', values=domain
        ).to_numpy(dtype=float)
        values = matrix[np.isfinite(matrix)]
        complete = np.isfinite(matrix).all(axis=0)
        icc_matrix = matrix[:, complete]
        point = compute_icc_variants(icc_matrix)
        alpha_result = student_reliability.loc[domain]
        alpha, alpha_lower, alpha_upper = map(
            float,
            re.match(
                r'^\s*([-+]?\d*\.?\d+)\s+\[([-+]?\d*\.?\d+),\s*'
                r'([-+]?\d*\.?\d+)\]',
                alpha_result['Krippendorff alpha [95% CI]'],
            ).groups(),
        )
        pairwise_differences = [
            abs(left - right)
            for ratings in matrix
            for left, right in combinations(ratings[np.isfinite(ratings)], 2)
        ]
        score_range = 9
        rows.append({
            'Rater Group': 'Students',
            'Measure': DOMAIN_LABELS[domain],
            'Possible range': score_range,
            'Mean': float(values.mean()),
            'Variance': float(values.var(ddof=1)),
            'Mean pairwise absolute difference (MAD)': float(np.mean(pairwise_differences)),
            'MAD / range': float(np.mean(pairwise_differences) / score_range),
            'Exact agreement (%)': pairwise_exact_agreement(matrix) * 100,
            'Krippendorff alpha [95% rater-bootstrap CI]': (
                f'{alpha:.3f} [{alpha_lower:.3f}, {alpha_upper:.3f}]'
            ),
            'ICC(2,1)': point[0],
            'ICC(3,1)': point[1],
            'ICC(2,5)': 5 * point[0] / (1 + 4 * point[0]),
            'ICC(3,5)': 5 * point[1] / (1 + 4 * point[1]),
            'ICC method': 'Balanced ANOVA',
            'ICC(2, full panel)': point[2],
            'ICC(3, full panel)': point[3],
            'ICC panel size': icc_matrix.shape[1],
        })

    expert_rows = expert_reliability.rename(columns={
        'ICC(2,1) [REML]': 'ICC(2,1)',
        'ICC(3,1) [REML]': 'ICC(3,1)',
        'ICC(2,5) [REML]': 'ICC(2,5)',
        'ICC(3,5) [REML]': 'ICC(3,5)',
        'Krippendorff alpha [95% rater-bootstrap CI]':
            'Krippendorff alpha [95% rater-bootstrap CI]',
    }).copy()
    expert_rows['Rater Group'] = 'Experts'
    expert_rows['ICC method'] = 'REML'
    expert_rows['ICC(2, full panel)'] = np.nan
    expert_rows['ICC(3, full panel)'] = np.nan
    expert_rows['ICC panel size'] = np.nan
    rows.extend(expert_rows.to_dict('records'))
    result = pd.DataFrame(rows)
    print(
        'Step 3 inter-rater agreement (student ICCs: balanced ANOVA; '
        'expert ICCs: REML for incomplete design):'
    )
    print(result.to_string(index=False, float_format=lambda value: f'{value:.3f}'))
    return result


def plot_agreement_comparison(df_reliability, output_dir=Path('outputs')):
    """Compare student and expert reliability coefficients and agreement measures."""
    required_columns = {
        'Rater Group', 'Measure', 'MAD / range', 'Exact agreement (%)',
        'Krippendorff alpha [95% rater-bootstrap CI]',
        'ICC(2,1)', 'ICC(3,1)', 'ICC(2,5)', 'ICC(3,5)',
    }
    if not required_columns.issubset(df_reliability.columns):
        raise ValueError('Expert reliability results are missing plotting columns')

    alpha = df_reliability[
        'Krippendorff alpha [95% rater-bootstrap CI]'
    ].astype(str).str.extract(
        r'^\s*([-+]?\d*\.?\d+)\s+\[([-+]?\d*\.?\d+),\s*([-+]?\d*\.?\d+)\]'
    ).apply(pd.to_numeric, errors='coerce')
    plot_data = df_reliability.copy()
    plot_data['Alpha'] = alpha[0]
    plot_data['Alpha lower'] = alpha[1]
    plot_data['Alpha upper'] = alpha[2]
    plot_data = plot_data.sort_values(
        'Alpha', ascending=True, na_position='last'
    ).reset_index(drop=True)

    colors = {'Students': '#0072B2', 'Experts': '#D55E00'}

    metric_specs = [
        ('Alpha', 'Alpha', 'o'),
        ('ICC(2,1)', 'ICC(2,1)', 's'),
        ('ICC(3,1)', 'ICC(3,1)', '^'),
        ('ICC(2,5)', 'ICC(2,5)', 'D'),
        ('ICC(3,5)', 'ICC(3,5)', 'v'),
    ]
    metric_offsets = np.linspace(-0.24, 0.24, len(metric_specs))
    coefficient_columns = ['Alpha'] + [
        column for _, column, _ in metric_specs[1:]
    ]
    finite_coefficients = plot_data[coefficient_columns].to_numpy(dtype=float)
    finite_coefficients = finite_coefficients[np.isfinite(finite_coefficients)]
    if not finite_coefficients.size:
        finite_coefficients = np.array([0.0, 1.0])
    axis_min = min(-0.2, float(finite_coefficients.min()) - 0.05)
    axis_max = max(1.0, float(finite_coefficients.max()) + 0.05)

    fig, (ax, stats_ax) = plt.subplots(
        1, 2, figsize=(14, 8.5), sharey=True,
        gridspec_kw={'width_ratios': [3, 1.55], 'wspace': 0.04},
    )
    y = np.arange(len(plot_data))
    for index, row in plot_data.iterrows():
        for offset, (metric, column, marker) in zip(metric_offsets, metric_specs):
            estimate = row[column]
            if not np.isfinite(estimate):
                continue
            point_y = index + offset
            if metric == 'Alpha':
                lower = row['Alpha lower']
                upper = row['Alpha upper']
                if np.isfinite(lower) and np.isfinite(upper):
                    ax.errorbar(
                        estimate, point_y,
                        xerr=[[
                            max(estimate - lower, 0),
                        ], [
                            max(upper - estimate, 0),
                        ]],
                        fmt='none', ecolor=colors[row['Rater Group']],
                        elinewidth=1.1, capsize=2, zorder=1,
                    )
            ax.scatter(
                estimate, point_y, marker=marker, s=38,
                color=colors[row['Rater Group']], edgecolor='white',
                linewidth=0.6, zorder=2,
            )
        mad_range = row['MAD / range']
        stats_ax.text(
            0.06, index,
            f'{row["Exact agreement (%)"]:.1f}%'
            if np.isfinite(row['Exact agreement (%)']) else 'n/a',
            ha='left', va='center', fontsize=8.5,
        )
        stats_ax.text(
            0.64, index,
            f'{mad_range:.3f}' if np.isfinite(mad_range) else 'n/a',
            ha='left', va='center', fontsize=8.5,
        )

    ax.axvline(0, color='#333333', linewidth=0.9)
    ax.set_xlim(axis_min, axis_max)
    ax.set_xticks(np.arange(np.floor(axis_min * 5) / 5, axis_max + 0.01, 0.2))
    ax.set_xlabel('Reliability coefficient')
    ax.set_yticks(
        y,
        [f'{group}: {measure}' for group, measure in zip(
            plot_data['Rater Group'], plot_data['Measure']
        )],
        fontsize=8.5,
    )
    ax.set_ylim(len(plot_data) - 0.5, -0.5)
    ax.grid(axis='x', alpha=0.2)
    ax.set_axisbelow(True)

    stats_ax.set_xlim(0, 1)
    stats_ax.set_xticks([])
    stats_ax.tick_params(axis='y', left=False, labelleft=False)
    for spine in stats_ax.spines.values():
        spine.set_visible(False)
    stats_ax.text(
        0.06, 1.015, 'Exact agr.', transform=stats_ax.transAxes,
        ha='left', va='bottom', fontsize=8.5, fontweight='bold',
    )
    stats_ax.text(
        0.64, 1.015, 'MAD/range', transform=stats_ax.transAxes,
        ha='left', va='bottom', fontsize=8.5, fontweight='bold',
    )
    stats_ax.set_ylim(ax.get_ylim())

    from matplotlib.lines import Line2D
    metric_handles = [
        Line2D(
            [0], [0], marker=marker, linestyle='none', markersize=6,
            markerfacecolor='#777777', markeredgecolor='white', label=metric,
        )
        for metric, _, marker in metric_specs
    ]
    scope_handles = [
        Line2D([0], [0], color=color, linewidth=2, label=scope)
        for scope, color in colors.items()
    ]
    fig.legend(
        handles=metric_handles, loc='lower center', bbox_to_anchor=(0.43, 0.065),
        ncol=len(metric_handles), frameon=False, title='Coefficient',
    )
    fig.legend(
        handles=scope_handles, loc='lower center', bbox_to_anchor=(0.43, 0.015),
        ncol=len(scope_handles), frameon=False, title='Rater group',
    )
    fig.suptitle(
        'Student and expert agreement by criterion and holistic score\n'
        'Alpha whiskers show rater-bootstrap 95% CIs; student ICCs use balanced ANOVA '
        'and expert ICCs use REML. '
        'Exact agreement and MAD/range are shown at right.',
        y=0.99,
    )
    fig.tight_layout(rect=(0, 0.13, 1, 0.94))
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    _save_figure(
        fig, output_dir / 'fig_step3_expert_agreement.pdf',
        dpi=150, bbox_inches='tight',
    )
    plt.close(fig)
    return output_dir / 'fig_step3_expert_agreement.png'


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
        student_panel_sizes=None, expert_panel_sizes=None, n_sims=2000, seed=43,
        n_boot=1000, bootstrap_type='parametric_random'):
    if bootstrap_type not in ('cluster', 'parametric_random', 'parametric_fixed'):
        raise ValueError(
            "bootstrap_type must be 'cluster', 'parametric_random', or 'parametric_fixed'"
        )
    student_panel_sizes = student_panel_sizes or list(range(1, 91))
    expert_panel_sizes = expert_panel_sizes or [1, 2, 3, 4, 5]
    rng = np.random.default_rng(seed)
    bootstrap_rng = np.random.default_rng(seed + 1)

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
        ratings = df_student_ratings[
            ['Recording', 'Rater', domain]
        ].rename(columns={
            'Recording': 'recording_id',
            'Rater': 'rater_id',
            domain: 'score',
        })
        for panel_result in _lmm_panel_reliability(
                ratings, student_panel_sizes, f'Student {domain}', n_boot,
                bootstrap_rng, bootstrap_type):
            criterion_rows.append({'Criterion': domain, **panel_result})
    student_criterion_result = pd.DataFrame(criterion_rows)
    print('Student parallel-panel reliability by criterion (LMM ICC(2,p)):')
    print(student_criterion_result.groupby('Criterion').agg(
        panel_sizes=('Panel Size', 'count'),
        median_icc_lmm=('ICC_LMM', 'median'),
    ).to_string(float_format=lambda value: f'{value:.3f}'))

    expert_measure_columns = [
        *EXPERT_CRITERIA,
        'Expert_Task2_Global_Percent',
        'Expert_Full_Exam_Percent',
    ]
    expert_panel_rows = []
    for measure in expert_measure_columns:
        measure_ratings = df_expert_ratings[['Recording', 'expert id', measure]].copy()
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
        ratings = measure_ratings.rename(columns={
            'Recording': 'recording_id',
            'expert id': 'rater_id',
            measure: 'score',
        })
        for panel_result in _lmm_panel_reliability(
                ratings, expert_panel_sizes, f'Expert {measure}', n_boot,
                bootstrap_rng, bootstrap_type):
            expert_panel_rows.append({'Measure': measure, **panel_result})
    expert_criterion_result = pd.DataFrame(expert_panel_rows)
    expert_criterion_labels = {
        **{criterion: criterion for criterion in EXPERT_CRITERIA},
        'Expert_Task2_Global_Percent': 'Task 2 + Global total (%)',
        'Expert_Full_Exam_Percent': 'Full exam total (%)',
    }
    print('Expert parallel-panel reliability by criterion (LMM ICC(2,p)):')
    print(expert_criterion_result.groupby('Measure', sort=False).agg(
        panel_sizes=('Panel Size', 'count'),
        median_icc_lmm=('ICC_LMM', 'median'),
    ).to_string(float_format=lambda value: f'{value:.3f}'))

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    def plot_calibration(correlation, efficiency_note):
        correlation_result = result[result['Correlation'].eq(correlation)]
        if correlation == 'Pearson':
            student_result = student_criterion_result[
                student_criterion_result['Criterion'].eq('Overall_Proficiency')
            ]
            expert_result = expert_criterion_result[
                expert_criterion_result['Measure'].eq('Expert_Task2_Global_Percent')
            ]
            reliability_column = 'ICC_LMM'
        else:
            student_result = correlation_result[
                correlation_result['Rater Group'].eq('Students')
            ]
            expert_result = correlation_result[
                correlation_result['Rater Group'].eq(expert_group_name)
            ]
            reliability_column = 'Median Reliability'
        fig, ax = plt.subplots(figsize=(10, 6))
        ax.plot(
            student_result['Panel Size'], student_result[reliability_column],
            color='#0072B2', linewidth=2, marker='o', label='Non-expert students',
        )
        if correlation != 'Pearson':
            ax.fill_between(
                student_result['Panel Size'], student_result['95% CI lower'],
                student_result['95% CI upper'], color='#0072B2', alpha=0.18,
            )
        else:
            ax.fill_between(
                student_result['Panel Size'],
                student_result['ICC_LMM 95% CI lower'],
                student_result['ICC_LMM 95% CI upper'],
                color='#0072B2', alpha=0.18,
                label=f'95% {bootstrap_type} bootstrap CI',
            )
        ax.plot(
            expert_result['Panel Size'], expert_result[reliability_column],
            color='#D55E00', linewidth=2, linestyle='--', marker='s',
            label=f'Adult experts ({n_expert_recordings} recordings)',
        )
        if correlation != 'Pearson':
            ax.fill_between(
                expert_result['Panel Size'], expert_result['95% CI lower'],
                expert_result['95% CI upper'], color='#D55E00', alpha=0.18,
            )
        else:
            ax.fill_between(
                expert_result['Panel Size'],
                expert_result['ICC_LMM 95% CI lower'],
                expert_result['ICC_LMM 95% CI upper'],
                color='#D55E00', alpha=0.18,
            )
        ax.axhline(0.80, color='#7F7F7F', linestyle='--', linewidth=1,
                   label='Acceptable reliability (0.80)')
        ax.axhline(0.90, color='#7F7F7F', linestyle='--', linewidth=1,
                   label='High precision (0.90)')
        ax.set_xlabel('Panel Size (m for students, k for experts)')
        y_label = (
            'LMM Parallel-Panel Reliability ICC(2,p)'
            if correlation == 'Pearson'
            else 'Empirical Parallel-Form Association (Spearman ρ)'
        )
        ax.set_ylabel(y_label)
        ax.set_xlim(0, max(student_panel_sizes) + 3)
        ax.set_ylim(0.4, 1)
        if correlation != 'Pearson':
            ax.text(
                0.02, 0.03, efficiency_note, transform=ax.transAxes, fontsize=9,
                va='bottom',
                bbox={'facecolor': 'white', 'edgecolor': '#CCCCCC', 'alpha': 0.9},
            )
        ax.legend(loc='lower right')
        title = (
            'LMM ICC(2,p) parallel-panel reliability by rater group'
            if correlation == 'Pearson'
            else f'{correlation} parallel-panel association by rater group'
        )
        ax.set_title(title)
        fig.tight_layout()
        suffix = '' if correlation == 'Pearson' else '_spearman'
        _save_figure(
            fig,
            output_dir / f'fig2_panel_size_calibration{suffix}.pdf',
            dpi=300, bbox_inches='tight',
        )
        plt.close(fig)

    fig, ax = plt.subplots(figsize=(10, 6))
    for domain_index, (domain, color) in enumerate(zip(DOMAINS, COLORS)):
        subset = student_criterion_result[
            student_criterion_result['Criterion'].eq(domain)
        ]
        ax.plot(
            subset['Panel Size'], subset['ICC_LMM'],
            color=color, linewidth=2, label=DOMAIN_LABELS[domain],
        )
        ax.fill_between(
            subset['Panel Size'], subset['ICC_LMM 95% CI lower'],
            subset['ICC_LMM 95% CI upper'], color=color, alpha=0.16,
            label=f'95% {bootstrap_type} bootstrap CI' if domain_index == 0 else None,
        )
    ax.axhline(0.80, color='#7F7F7F', linestyle='--', linewidth=1,
               label='Acceptable reliability (0.80)')
    ax.axhline(0.90, color='#7F7F7F', linestyle='--', linewidth=1,
               label='High precision (0.90)')
    ax.set_xlabel('Student Panel Size (m)')
    ax.set_ylabel('LMM Parallel-Panel Reliability ICC(2,p)')
    ax.set_xlim(0, max(student_panel_sizes) + 3)
    ax.set_ylim(0, 1)
    ax.set_title('Student LMM ICC(2,p) reliability by rating criterion')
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
        if not subset['ICC_LMM'].notna().any():
            ax.plot([], [], color=color, linestyle=':', linewidth=1.2,
                    label=f'{expert_criterion_labels[measure]} (constant)')
            continue
        is_total = measure in {
            'Expert_Task2_Global_Percent', 'Expert_Full_Exam_Percent'
        }
        ax.plot(
            subset['Panel Size'], subset['ICC_LMM'],
            color=color, linewidth=2.8 if is_total else 1.5,
            linestyle='--' if is_total else '-',
            marker='o' if is_total else None,
            label=expert_criterion_labels[measure],
        )
    ax.axhline(0.80, color='#7F7F7F', linestyle='--', linewidth=1,
               label='Acceptable reliability (0.80)')
    ax.axhline(0.90, color='#7F7F7F', linestyle=':', linewidth=1,
               label='High precision (0.90)')
    ax.set_xlabel('Expert Panel Size (k)')
    ax.set_ylabel('LMM Parallel-Panel Reliability ICC(2,p)')
    ax.set_xticks(expert_panel_sizes)
    ax.set_ylim(0, 1)
    ax.set_title('Expert LMM ICC(2,p) reliability by criterion and total')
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


def _fit_lmm_variance_components(ratings, panel_name, verbose=True):
    import statsmodels.formula.api as smf

    data = ratings[['recording_id', 'rater_id', 'score']].copy()
    data['score'] = pd.to_numeric(data['score'], errors='raise')
    data = data.dropna(subset=['recording_id', 'rater_id', 'score'])
    if data.empty or not np.isfinite(data['score'].to_numpy(dtype=float)).all():
        raise ValueError(f'{panel_name} ratings must contain finite scores and IDs')
    if data['recording_id'].nunique() < 2 or data['rater_id'].nunique() < 2:
        raise ValueError(f'{panel_name} ratings need at least two recordings and raters')
    data['recording_code'], recording_levels = pd.factorize(
        data['recording_id'], sort=False
    )
    data['rater_code'], _ = pd.factorize(data['rater_id'], sort=False)

    if verbose:
        print(f'Fitting REML mixed model for {panel_name}...', file=sys.stderr)
        print(data.head(n=10), file=sys.stderr)
    model = smf.mixedlm(
        'score ~ 1',
        data,
        groups=np.ones(len(data)),
        re_formula='0',
        vc_formula={
            'speaker': '0 + C(recording_code)',
            'rater': '0 + C(rater_code)',
        },
    )
    result = None
    fit_errors = []
    # for optimizer in ('cg'):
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
    random_effects = next(iter(result.random_effects.values()))
    speaker_effects = np.array([
        random_effects[f'speaker[C(recording_code)[{index}]]']
        for index in range(len(recording_levels))
    ], dtype=float)
    if verbose:
        print(
            f'sigma2_speaker={variance_components["speaker"]:.4f}, '
            f'sigma2_rater={variance_components["rater"]:.4f}',
            file=sys.stderr,
        )
    return {
        'intercept': float(result.fe_params.iloc[0]),
        'speaker_effects': speaker_effects,
        'sigma2_speaker': float(variance_components['speaker']),
        'sigma2_rater': float(variance_components['rater']),
        'sigma2_error': float(result.scale),
    }


def _cluster_lmm_bootstrap(ratings, n_boot, rng):
    """Resample speaker rows and rater columns, then refit the LMM."""
    speaker, speaker_levels = pd.factorize(ratings['recording_id'], sort=False)
    rater, rater_levels = pd.factorize(ratings['rater_id'], sort=False)
    scores = pd.DataFrame({
        'speaker': speaker, 'rater': rater, 'score': ratings['score'].to_numpy()
    }).pivot(index='speaker', columns='rater', values='score').reindex(
        index=range(len(speaker_levels)), columns=range(len(rater_levels))
    ).to_numpy(dtype=float)
    bootstrap_variances = []
    for _ in range(n_boot):
        sampled_speakers = rng.integers(len(speaker_levels), size=len(speaker_levels))
        sampled_raters = rng.integers(len(rater_levels), size=len(rater_levels))
        sampled_scores = scores[np.ix_(sampled_speakers, sampled_raters)]
        speaker_ids, rater_ids = np.indices(sampled_scores.shape)
        observed = np.isfinite(sampled_scores)
        bootstrap_ratings = pd.DataFrame({
            'recording_id': speaker_ids[observed],
            'rater_id': rater_ids[observed],
            'score': sampled_scores[observed],
        })
        try:
            bootstrap_components = _fit_lmm_variance_components(
                bootstrap_ratings, 'Cluster bootstrap'
            )
        except (RuntimeError, ValueError, np.linalg.LinAlgError):
            continue
        bootstrap_variances.append([
            bootstrap_components['sigma2_speaker'],
            bootstrap_components['sigma2_rater'],
            bootstrap_components['sigma2_error'],
        ])
    if n_boot and len(bootstrap_variances) < n_boot:
        warnings.warn(
            f'{n_boot - len(bootstrap_variances)} of {n_boot} cluster bootstrap '
            'fits failed', RuntimeWarning
        )
    return np.asarray(bootstrap_variances, dtype=float).reshape(-1, 3)


def _crossed_anova_bootstrap_variances(ratings, simulated):
    speaker, speaker_levels = pd.factorize(ratings['recording_id'], sort=False)
    rater, rater_levels = pd.factorize(ratings['rater_id'], sort=False)
    n_speakers, n_raters, n_obs = len(speaker_levels), len(rater_levels), len(ratings)
    speaker_design = np.eye(n_speakers)[speaker]
    rater_design = np.eye(n_raters)[rater]
    counts = speaker_design.T @ rater_design
    speaker_counts = counts.sum(axis=1)
    rater_counts = counts.sum(axis=0)

    speaker_ss = n_obs - np.square(speaker_counts).sum() / n_obs
    rater_ss = n_obs - np.square(rater_counts).sum() / n_obs
    cross = np.square(counts)
    moment_matrix = np.array([
        [speaker_ss, (cross / speaker_counts[:, None]).sum()
         - np.square(rater_counts).sum() / n_obs, n_speakers - 1],
        [(cross / rater_counts[None, :]).sum()
         - np.square(speaker_counts).sum() / n_obs, rater_ss, n_raters - 1],
        [speaker_ss, rater_ss, n_obs - 1],
    ])
    if np.linalg.matrix_rank(moment_matrix) < 3:
        raise ValueError('Cannot estimate crossed ANOVA components for this rating design')

    grand = np.square(simulated.sum(axis=1)) / n_obs
    sums_of_squares = np.stack([
        (np.square(simulated @ speaker_design) / speaker_counts).sum(axis=1) - grand,
        (np.square(simulated @ rater_design) / rater_counts).sum(axis=1) - grand,
        np.square(simulated).sum(axis=1) - grand,
    ], axis=1)
    # Crossed ANOVA method-of-moments estimates can be negative at the boundary.
    return np.maximum(np.linalg.solve(moment_matrix, sums_of_squares.T).T, 0)


def _parametric_lmm_bootstrap(ratings, components, n_boot, rng):
    """Draw new speaker/rater effects and estimate nonnegative ANOVA components."""
    speaker, speaker_levels = pd.factorize(ratings['recording_id'], sort=False)
    rater, rater_levels = pd.factorize(ratings['rater_id'], sort=False)
    simulated = (
        components['intercept']
        + rng.normal(
            0, np.sqrt(components['sigma2_speaker']),
            (n_boot, len(speaker_levels)),
        )[:, speaker]
        + rng.normal(
            0, np.sqrt(components['sigma2_rater']),
            (n_boot, len(rater_levels)),
        )[:, rater]
        + rng.normal(0, np.sqrt(components['sigma2_error']), (n_boot, len(ratings)))
    )
    return _crossed_anova_bootstrap_variances(ratings, simulated)


def _parametric_fixed_lmm_bootstrap(ratings, components, n_boot, rng):
    """Hold fitted speaker effects fixed while drawing raters and residuals."""
    speaker, speaker_levels = pd.factorize(ratings['recording_id'], sort=False)
    rater, rater_levels = pd.factorize(ratings['rater_id'], sort=False)
    if len(components['speaker_effects']) != len(speaker_levels):
        raise ValueError('Fitted speaker effects do not match the rating data')
    simulated = (
        components['intercept'] + components['speaker_effects'][speaker]
        + rng.normal(
            0, np.sqrt(components['sigma2_rater']),
            (n_boot, len(rater_levels)),
        )[:, rater]
        + rng.normal(0, np.sqrt(components['sigma2_error']), (n_boot, len(ratings)))
    )
    return _crossed_anova_bootstrap_variances(ratings, simulated)


def _lmm_panel_reliability(
        ratings, panel_sizes, panel_name, n_boot=1000, rng=None,
        bootstrap_type='parametric_random'):
    if bootstrap_type not in ('cluster', 'parametric_random', 'parametric_fixed'):
        raise ValueError(
            "bootstrap_type must be 'cluster', 'parametric_random', or 'parametric_fixed'"
        )
    if not isinstance(n_boot, (int, np.integer)) or n_boot < 0:
        raise ValueError('The number of LMM bootstrap samples must be a non-negative integer')
    if rng is None:
        rng = np.random.default_rng(43)
    ratings = ratings.copy()
    ratings['score'] = pd.to_numeric(ratings['score'], errors='raise')
    if ratings[['recording_id', 'rater_id', 'score']].isna().any().any():
        raise ValueError(f'{panel_name} ratings must have complete scores and IDs')
    if not np.isfinite(ratings['score'].to_numpy(dtype=float)).all():
        raise ValueError(f'{panel_name} ratings must contain finite scores')
    if ratings['recording_id'].nunique() < 2 or ratings['rater_id'].nunique() < 2:
        raise ValueError(f'{panel_name} ratings need at least two recordings and raters')
    if ratings['score'].nunique() < 2:
        return [
            {
                'Panel Size': panel_size,
                'ICC_LMM': np.nan,
                'ICC_LMM 95% CI lower': np.nan,
                'ICC_LMM 95% CI upper': np.nan,
            }
            for panel_size in panel_sizes
        ]

    components = _fit_lmm_variance_components(ratings, panel_name)
    sigma2_speaker = components['sigma2_speaker']
    sigma2_rater = components['sigma2_rater']
    sigma2_error = components['sigma2_error']
    bootstrap_iccs = {panel_size: [] for panel_size in panel_sizes}
    if bootstrap_type == 'parametric_random' and n_boot:
        bootstrap_variances = _parametric_lmm_bootstrap(ratings, components, n_boot, rng)
    elif bootstrap_type == 'parametric_fixed' and n_boot:
        bootstrap_variances = _parametric_fixed_lmm_bootstrap(
            ratings, components, n_boot, rng
        )
    else:
        bootstrap_variances = _cluster_lmm_bootstrap(ratings, n_boot, rng)
    for bootstrap_speaker, bootstrap_rater, bootstrap_error in bootstrap_variances:
        bootstrap_other = bootstrap_rater + bootstrap_error
        for panel_size in panel_sizes:
            denominator = bootstrap_speaker + bootstrap_other / panel_size
            if denominator > 0:
                bootstrap_iccs[panel_size].append(
                    bootstrap_speaker / denominator
                )

    rows = []
    for panel_size in panel_sizes:
        denominator = sigma2_speaker + (sigma2_rater + sigma2_error) / panel_size
        samples = bootstrap_iccs[panel_size]
        if n_boot and len(samples) < len(bootstrap_variances):
            warnings.warn(
                f'{panel_name}: {len(bootstrap_variances) - len(samples)} bootstrap '
                f'ICC estimates were undefined at panel size {panel_size}', RuntimeWarning
            )
        lower, upper = (
            np.percentile(samples, [2.5, 97.5])
            if samples else (np.nan, np.nan)
        )
        rows.append({
            'Panel Size': panel_size,
            'ICC_LMM': sigma2_speaker / denominator if denominator > 0 else np.nan,
            'ICC_LMM 95% CI lower': lower,
            'ICC_LMM 95% CI upper': upper,
        })
    return rows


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
    delta_upper = delta_max + delta_padding
    delta_lower = min(delta_min - delta_padding, -delta_upper / 3)
    ax2.set_ylim(delta_lower, delta_upper)
    ax1.set_title('Empirical, ANOVA, and LMM parallel-panel ICC validation')
    handles, labels = ax1.get_legend_handles_labels()
    delta_handles, delta_labels = ax2.get_legend_handles_labels()
    ax1.legend(
        handles + delta_handles, labels + delta_labels,
        loc='lower right', ncol=2, fontsize=8,
    )
    ax1.text(
        0.09, 0.04,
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


def scale_equating_analysis(df_ratings, output_dir=Path('outputs'), label_map=None):
    agg_spec = {
        'Overall_Proficiency': 'mean',
        'Comprehensibility': 'mean',
        'Foreign_Accent': 'mean',
        'Adult_Score': 'first',
    }
    if 'Adult_Full_Exam_Score' in df_ratings.columns:
        agg_spec['Adult_Full_Exam_Score'] = 'first'
    grouped = df_ratings.groupby('Recording').agg(agg_spec).reset_index()
    grouped = grouped.dropna(subset=['Adult_Score']).copy()
    if len(grouped) < 2:
        raise ValueError('Scale equating requires at least two recordings with expert scores')
    grouped['Student_Prof_Pct'] = (grouped['Overall_Proficiency'] - 1) / 9 * 100
    grouped['Diff_Adult_minus_Student'] = grouped['Adult_Score'] - grouped['Student_Prof_Pct']
    grouped['Mean_Score'] = (grouped['Adult_Score'] + grouped['Student_Prof_Pct']) / 2
    bias = grouped['Diff_Adult_minus_Student'].mean()
    # Sample SD (ddof=1) is standard for Bland-Altman 95% LoA
    sd_diff = grouped['Diff_Adult_minus_Student'].std(ddof=1)
    upper, lower = bias + 1.96 * sd_diff, bias - 1.96 * sd_diff
    slope, intercept, r_value, p_value, _ = stats.linregress(
        grouped['Overall_Proficiency'], grouped['Adult_Score']
    )
    cutoff_student = (60 - intercept) / slope
    print(f'Pearson r = {r_value:.3f} (p = {p_value:.4f})')
    print(f'Adult score (%) = {slope:.2f} × Student score + {intercept:.2f}')
    print(f'Bland–Altman bias = {bias:.2f}%; 95% limits = [{lower:.2f}%, {upper:.2f}%]')
    print(f'CCE A2 60% threshold maps to student score {cutoff_student:.2f}/10')
    if 'Adult_Full_Exam_Score' in grouped.columns and grouped['Adult_Full_Exam_Score'].notna().sum() >= 2:
        fe_slope, fe_intercept, fe_r, fe_p, _ = stats.linregress(
            grouped['Overall_Proficiency'], grouped['Adult_Full_Exam_Score']
        )
        fe_bias = (grouped['Adult_Full_Exam_Score'] - grouped['Student_Prof_Pct']).mean()
        print(
            f'Full-exam comparison (23 max pts): Pearson r = {fe_r:.3f} (p = {fe_p:.4f}), '
            f'Adult (%) = {fe_slope:.2f} × Student + {fe_intercept:.2f}, '
            f'Bland–Altman bias = {fe_bias:.2f}%'
        )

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
        ax1.annotate(format_recording_label(row['Recording'], label_map), (row['Overall_Proficiency'], row['Adult_Score']),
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
        ax2.annotate(format_recording_label(row['Recording'], label_map), (row['Mean_Score'], row['Diff_Adult_minus_Student']),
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



def pairwise_exact_agreement(matrix):
    """Compute pairwise exact agreement fraction across raters sharing each target."""
    matrix = np.asarray(matrix, dtype=float)
    agree, total = 0, 0
    for row in matrix:
        vals = row[np.isfinite(row)]
        n = len(vals)
        if n < 2:
            continue
        for i in range(n):
            for j in range(i + 1, n):
                total += 1
                if vals[i] == vals[j]:
                    agree += 1
    return agree / total if total else np.nan


def cronbach_alpha(df_items):
    """Compute Cronbach's alpha for a DataFrame of item columns."""
    clean = df_items.dropna()
    k = clean.shape[1]
    if k < 2 or len(clean) < 2:
        return np.nan
    values = clean.to_numpy(dtype=float)
    item_vars = values.var(axis=0, ddof=1)
    tot_var = values.sum(axis=1).var(ddof=1)
    if tot_var <= 0:
        return np.nan
    return float((k / (k - 1)) * (1 - item_vars.sum() / tot_var))


def _label_sort_key(label):
    match = re.fullmatch(r'R(\d+)', str(label))
    return (0, int(match.group(1))) if match else (1, str(label))


def _safe_interval_alpha(matrix):
    matrix = np.asarray(matrix, dtype=float)
    values = matrix[np.isfinite(matrix)]
    if values.size < 2 or np.unique(values).size < 2:
        return np.nan
    return float(krippendorff.alpha(reliability_data=matrix.T, level_of_measurement='interval'))


def expert_criterion_summary(df_expert_ratings, df_student_ratings=None, output_dir=Path('outputs')):
    """Summarize raw expert rubric distributions, ceiling rates, and agreement per criterion."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    student_keys = None
    if df_student_ratings is not None:
        student_keys = set(df_student_ratings['Recording'].map(recording_key).dropna())

    e1_mask = df_expert_ratings['expert id'].eq(1)
    has_e1 = bool(e1_mask.any())
    other_mask = ~e1_mask
    n_e1 = int(e1_mask.sum())
    n_other = int(other_mask.sum())
    rec_means_all = df_expert_ratings.groupby('Recording_Key')[EXPERT_CRITERIA].mean()
    rec_means_student = (
        df_expert_ratings[df_expert_ratings['Recording_Key'].isin(student_keys)]
        .groupby('Recording_Key')[EXPERT_CRITERIA]
        .mean()
        if student_keys
        else None
    )

    rows = []
    for criterion in EXPERT_CRITERIA:
        maximum = EXPERT_CRITERION_MAX[criterion]
        values = df_expert_ratings[criterion]
        counts = values.astype(int).value_counts().sort_index().to_dict()
        counts_str = ', '.join(f'{score}:{cnt}' for score, cnt in counts.items())
        mat_all = df_expert_ratings.pivot_table(
            index='Recording_Key', columns='expert id', values=criterion
        ).to_numpy(dtype=float)
        mat_no1 = df_expert_ratings.loc[other_mask].pivot_table(
            index='Recording_Key', columns='expert id', values=criterion
        ).to_numpy(dtype=float)

        row = {
            'Criterion': criterion,
            'Scope': EXPERT_CRITERION_SCOPE[criterion],
            'Max': maximum,
            'Mean': float(values.mean()),
            'SD': float(values.std(ddof=1)),
            '% at max': float(values.eq(maximum).mean() * 100),
            'Score counts': counts_str,
        }
        if has_e1:
            row[f'E1 non-max (/{n_e1})'] = int(df_expert_ratings.loc[e1_mask, criterion].lt(maximum).sum())
            row[f'Others non-max (/{n_other})'] = int(df_expert_ratings.loc[other_mask, criterion].lt(maximum).sum())
            row['Exact agr (all)'] = pairwise_exact_agreement(mat_all)
            row['Exact agr (excl E1)'] = pairwise_exact_agreement(mat_no1)
            row['Alpha ord (all)'] = krippendorff_alpha_ordinal(mat_all)
            row['Alpha ord (excl E1)'] = krippendorff_alpha_ordinal(mat_no1)
        else:
            row[f'Non-max (/{len(df_expert_ratings)})'] = int(values.lt(maximum).sum())
            row['Exact agr'] = pairwise_exact_agreement(mat_all)
            row['Alpha ord'] = krippendorff_alpha_ordinal(mat_all)
        row['Rec-mean SD (18)'] = float(rec_means_all[criterion].std(ddof=1))
        row['Rec-mean SD (8 student)'] = (
            float(rec_means_student[criterion].std(ddof=1))
            if rec_means_student is not None
            else np.nan
        )
        rows.append(row)

    df_summary = pd.DataFrame(rows)
    print(
        f"Expert criterion summary ({len(df_expert_ratings)} ratings across "
        f"{df_expert_ratings['Recording_Key'].nunique()} recordings, "
        f"{df_expert_ratings['expert id'].nunique()} experts):"
    )
    print(df_summary.to_string(index=False, float_format=lambda x: f'{x:.3f}'))

    scope_colors = {
        'Task1': '#56B4E9',
        'Task2': '#009E73',
        'Task3': '#CC79A7',
        'Global': '#E69F00',
    }
    e1_col = f'E1 non-max (/{n_e1})'
    other_col = f'Others non-max (/{n_other})'
    exact_col = 'Exact agr (all)' if has_e1 else 'Exact agr'
    alpha_col = 'Alpha ord (all)' if has_e1 else 'Alpha ord'
    plot_df = df_summary.iloc[::-1].reset_index(drop=True)
    y = np.arange(len(plot_df))

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(15, 6.5), sharey=True)
    bar_colors = [scope_colors[s] for s in plot_df['Scope']]
    ax1.barh(y, plot_df['% at max'], color=bar_colors, alpha=0.88, edgecolor='white')
    ax1.axvline(90, color='#D55E00', linestyle='--', linewidth=1.2, label='90% ceiling reference')
    for idx, row in plot_df.iterrows():
        tag = ''
        if row['% at max'] == 100.0:
            tag = ' (const.)'
        elif has_e1 and row[other_col] == 0 and row[e1_col] > 0:
            tag = ' (E1 only)'
        ax1.text(
            min(row['% at max'] + 1.0, 101.0), idx,
            f"{row['% at max']:.1f}%{tag}", va='center', ha='left', fontsize=8.5
        )
    ax1.set_xlim(0, 126)
    ax1.set_yticks(y, plot_df['Criterion'])
    ax1.set_xlabel('Ratings at rubric maximum (%)')
    ax1.set_title('Ceiling rates across expert criteria')
    from matplotlib.patches import Patch
    legend_handles = [Patch(color=c, label=s) for s, c in scope_colors.items()]
    ax1.legend(handles=legend_handles, loc='lower left', fontsize=8.5, ncol=2)

    height = 0.36
    ax2.barh(
        y + height / 2, plot_df[exact_col], height=height,
        color='#4C72B0', alpha=0.88, label='Pairwise exact agreement'
    )
    alpha_vals = plot_df[alpha_col].to_numpy(dtype=float)
    valid_alpha = np.isfinite(alpha_vals)
    ax2.barh(
        y[valid_alpha] - height / 2, alpha_vals[valid_alpha], height=height,
        color='#D55E00', alpha=0.88, label="Ordinal Krippendorff's alpha"
    )
    for idx, val in enumerate(alpha_vals):
        if np.isfinite(val):
            ax2.text(
                max(val, 0) + 0.015, idx - height / 2, f'{val:.2f}',
                va='center', ha='left', fontsize=8
            )
        else:
            ax2.text(0.015, idx - height / 2, 'const. (NaN)', va='center', ha='left', fontsize=8, color='#555555')
    ax2.axvline(0, color='#333333', linewidth=0.9)
    ax2.set_xlim(-0.15, 1.15)
    ax2.set_xlabel('Agreement coefficient')
    ax2.set_title('Exact agreement vs. chance-corrected alpha (ceiling paradox)')
    ax2.legend(loc='lower right', fontsize=8.5)

    fig.suptitle('Expert Rubric Criteria: Ceiling Effects and Inter-Rater Agreement (N = 18 recordings)', y=1.01)
    fig.tight_layout()
    _save_figure(fig, output_dir / 'fig_expert_1_criterion_distributions.pdf', dpi=150, bbox_inches='tight')
    plt.close(fig)
    return df_summary


def expert_criteria_icc_comparison(
    df_expert_ratings,
    output_dir=Path('outputs'),
    panel_sizes=(1, 2, 3, 4, 5),
    delta_tolerance=0.01,
):
    """Compare one-way and two-way REML ICC projections for each expert criterion."""
    import statsmodels.formula.api as smf

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    panel_sizes = tuple(panel_sizes)
    if not panel_sizes or any(
        not isinstance(size, (int, np.integer)) or size < 1 for size in panel_sizes
    ):
        raise ValueError('Panel sizes must be positive integers')

    def fit_variance_model(data, variance_components, methods):
        model = smf.mixedlm(
            'score ~ 1',
            data,
            groups=np.ones(len(data)),
            re_formula='0',
            vc_formula=variance_components,
        )
        errors = []
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')
            for method in methods:
                try:
                    result = model.fit(reml=True, method=method, disp=False)
                    variances = np.asarray(result.vcomp, dtype=float)
                    if (
                        result.converged
                        and np.isfinite(variances).all()
                        and np.isfinite(result.scale)
                    ):
                        return result, method, None
                    errors.append(f'{method} did not converge to finite estimates')
                except Exception as error:
                    errors.append(f'{method}: {error}')
        return None, None, '; '.join(errors)

    comparison_rows = []
    variance_rows = []
    for criterion in EXPERT_CRITERIA:
        data = df_expert_ratings[
            ['Recording_Key', 'expert id', criterion]
        ].rename(columns={
            'Recording_Key': 'recording_id',
            'expert id': 'rater_id',
            criterion: 'score',
        }).copy()
        data['score'] = pd.to_numeric(data['score'], errors='coerce')
        data = data.dropna(subset=['recording_id', 'rater_id', 'score'])
        data = data[np.isfinite(data['score'].to_numpy(dtype=float))]
        status = 'fitted'
        one_way_method = two_way_method = None
        one_way = two_way = None
        if data['score'].nunique() < 2:
            status = 'constant scores; ICC undefined'
        elif data['recording_id'].nunique() < 2 or data['rater_id'].nunique() < 2:
            status = 'insufficient speakers or raters'
        else:
            data['speaker_code'], _ = pd.factorize(data['recording_id'], sort=False)
            data['rater_code'], _ = pd.factorize(data['rater_id'], sort=False)
            one_way, one_way_method, one_way_error = fit_variance_model(
                data,
                {'speaker': '0 + C(speaker_code)'},
                ('lbfgs', 'powell', 'cg'),
            )
            two_way, two_way_method, two_way_error = fit_variance_model(
                data,
                {
                    'speaker': '0 + C(speaker_code)',
                    'rater': '0 + C(rater_code)',
                },
                ('powell', 'cg'),
            )
            if one_way is None or two_way is None:
                status = '; '.join(
                    message for message in (
                        f'one-way failed: {one_way_error}' if one_way is None else None,
                        f'two-way failed: {two_way_error}' if two_way is None else None,
                    ) if message
                )

        one_way_variances = {}
        two_way_variances = {}
        if one_way is not None:
            one_way_variances = dict(zip(
                one_way.model.exog_vc.names, np.asarray(one_way.vcomp, dtype=float)
            ))
        if two_way is not None:
            two_way_variances = dict(zip(
                two_way.model.exog_vc.names, np.asarray(two_way.vcomp, dtype=float)
            ))
        speaker_var_1 = one_way_variances.get('speaker', np.nan)
        residual_var_1 = float(one_way.scale) if one_way is not None else np.nan
        speaker_var_2 = two_way_variances.get('speaker', np.nan)
        rater_var_2 = two_way_variances.get('rater', np.nan)
        residual_var_2 = float(two_way.scale) if two_way is not None else np.nan
        variance_rows.append({
            'Criterion': criterion,
            'Speaker variance ICC1': speaker_var_1,
            'Residual variance ICC1': residual_var_1,
            'Speaker variance ICC2': speaker_var_2,
            'Rater variance ICC2': rater_var_2,
            'Residual variance ICC2': residual_var_2,
            'ICC1 optimizer': one_way_method or '',
            'ICC2 optimizer': two_way_method or '',
            'Fit status': status,
        })

        for panel_size in panel_sizes:
            denominator_1 = (
                speaker_var_1 + residual_var_1 / panel_size
                if np.isfinite(speaker_var_1) and np.isfinite(residual_var_1)
                else np.nan
            )
            denominator_2 = (
                speaker_var_2 + (rater_var_2 + residual_var_2) / panel_size
                if all(np.isfinite(value) for value in (
                    speaker_var_2, rater_var_2, residual_var_2
                ))
                else np.nan
            )
            icc_1 = speaker_var_1 / denominator_1 if denominator_1 > 0 else np.nan
            icc_2 = speaker_var_2 / denominator_2 if denominator_2 > 0 else np.nan
            delta = icc_2 - icc_1
            relative_difference = (
                delta / icc_1 * 100
                if np.isfinite(delta) and np.isfinite(icc_1) and icc_1 != 0
                else np.nan
            )
            comparison_rows.append({
                'Criterion': criterion,
                'Panel Size (k)': panel_size,
                'ICC(1,k)': icc_1,
                'ICC(2,k)': icc_2,
                'Absolute Delta': delta,
                'Relative Difference (%)': relative_difference,
            })

    df_comparison = pd.DataFrame(comparison_rows)
    df_variances = pd.DataFrame(variance_rows)
    df_comparison.to_csv(
        output_dir / 'expert_criteria_icc_oneway_vs_twoway.csv', index=False
    )
    print('Expert criteria one-way vs. two-way REML ICC projections:')
    print(df_comparison.to_string(
        index=False, float_format=lambda value: f'{value:.3f}'
    ))
    print('\nExpert criterion REML variance components and fit diagnostics:')
    print(df_variances.to_string(
        index=False, float_format=lambda value: f'{value:.4f}'
    ))

    max_abs_delta = df_comparison.groupby('Criterion')['Absolute Delta'].apply(
        lambda values: values.abs().max()
    )
    negligible_delta = max_abs_delta[
        max_abs_delta.le(delta_tolerance) & max_abs_delta.notna()
    ].index.tolist()
    print(
        f'\nCriteria with max |ICC(2,k) - ICC(1,k)| ≤ {delta_tolerance:.3f}: '
        f'{", ".join(negligible_delta) if negligible_delta else "none"}'
    )

    ncols = 4
    nrows = int(np.ceil(len(EXPERT_CRITERIA) / ncols))
    fig, axes = plt.subplots(
        nrows, ncols, figsize=(16, 3.8 * nrows), sharex=True, sharey=True
    )
    axes = np.asarray(axes).ravel()
    for ax, criterion in zip(axes, EXPERT_CRITERIA):
        subset = df_comparison[df_comparison['Criterion'].eq(criterion)]
        suffix = ' †' if criterion in negligible_delta else ''
        ax.plot(
            subset['Panel Size (k)'], subset['ICC(1,k)'],
            marker='o', color='#0072B2', label='One-way ICC(1,k)'
        )
        ax.plot(
            subset['Panel Size (k)'], subset['ICC(2,k)'],
            marker='s', color='#D55E00', label='Two-way ICC(2,k)'
        )
        ax.axhline(0.80, color='#7F7F7F', linestyle='--', linewidth=1, label='ICC = 0.80')
        ax.axhline(0.90, color='#009E73', linestyle=':', linewidth=1, label='ICC = 0.90')
        ax.set_title(f'{criterion}{suffix}', fontsize=9)
        ax.set_xticks(panel_sizes)
        ax.set_ylim(-0.02, 1.02)
        ax.grid(axis='y', alpha=0.2)
    for ax in axes[len(EXPERT_CRITERIA):]:
        ax.set_visible(False)
    for ax in axes[::ncols]:
        ax.set_ylabel('Projected panel reliability')
    for ax in axes[-ncols:]:
        if ax.get_visible():
            ax.set_xlabel('Panel size (k)')
    handles, labels = axes[0].get_legend_handles_labels()
    fig.legend(handles, labels, loc='upper center', ncol=4, frameon=False)
    fig.suptitle(
        'Expert Criteria: One-Way vs. Two-Way Random-Effects ICC by Panel Size\n'
        f'† Maximum absolute difference ≤ {delta_tolerance:.2f}',
        y=1.02,
    )
    fig.tight_layout(rect=(0, 0, 1, 0.96))
    _save_figure(
        fig,
        output_dir / 'expert_criteria_icc_oneway_vs_twoway.pdf',
        dpi=300,
        bbox_inches='tight',
    )
    plt.close(fig)
    return df_comparison, df_variances


def expert_rater_and_agreement_analysis(
    df_expert_ratings, df_student_ratings=None, label_map=None, output_dir=Path('outputs')
):
    """Analyze expert strictness in the incomplete design, total-score alpha, and recording profiles."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    student_keys = (
        set(df_student_ratings['Recording'].map(recording_key).dropna())
        if df_student_ratings is not None
        else set()
    )

    rec_means_full = df_expert_ratings.groupby('Recording_Key')['Expert_Full_Exam_Percent'].mean()
    outlier_key = str(rec_means_full.idxmin())
    outlier_label = format_recording_label(outlier_key, label_map)

    nonmax_per_row = sum(
        df_expert_ratings[c].lt(EXPERT_CRITERION_MAX[c]).astype(int) for c in EXPERT_CRITERIA
    )
    df_work = df_expert_ratings.copy()
    df_work['Nonmax_criteria'] = nonmax_per_row

    peer_diffs_full = pd.Series(index=df_work.index, dtype=float)
    peer_diffs_t2g = pd.Series(index=df_work.index, dtype=float)
    for rec_key, grp in df_work.groupby('Recording_Key'):
        for idx, row in grp.iterrows():
            peers = grp[grp['expert id'].ne(row['expert id'])]
            if not peers.empty:
                peer_diffs_full.loc[idx] = row['Expert_Full_Exam_Total'] - peers['Expert_Full_Exam_Total'].mean()
                peer_diffs_t2g.loc[idx] = row['Expert_Task2_Global_Total'] - peers['Expert_Task2_Global_Total'].mean()
    df_work['Peer_diff_full'] = peer_diffs_full
    df_work['Peer_diff_t2g'] = peer_diffs_t2g

    strict_rows = []
    for expert_id, grp in df_work.groupby('expert id'):
        strict_rows.append({
            'Expert ID': int(expert_id),
            'N recordings': len(grp),
            'Mean Full Exam (/23)': float(grp['Expert_Full_Exam_Total'].mean()),
            'Mean Task2+Global (/14)': float(grp['Expert_Task2_Global_Total'].mean()),
            'Peer-adj diff Full (/23)': float(grp['Peer_diff_full'].mean()),
            'Peer-adj diff T2+G (/14)': float(grp['Peer_diff_t2g'].mean()),
            'Mean non-max criteria/rec': float(grp['Nonmax_criteria'].mean()),
        })
    df_expert_strictness = (
        pd.DataFrame(strict_rows)
        .sort_values('Peer-adj diff Full (/23)')
        .reset_index(drop=True)
    )

    has_e1 = bool(df_work['expert id'].eq(1).any())
    subsets = [('All 18 recordings', df_work)]
    if has_e1:
        subsets.append(('All 18 (excl. Expert 1)', df_work[df_work['expert id'].ne(1)]))
    subsets.append((f'17 recordings (excl. {outlier_label})', df_work[df_work['Recording_Key'].ne(outlier_key)]))
    if has_e1:
        subsets.append((
            f'17 recordings (excl. {outlier_label} & E1)',
            df_work[df_work['Recording_Key'].ne(outlier_key) & df_work['expert id'].ne(1)],
        ))
    if student_keys:
        subsets.append(('8 student-rated recordings', df_work[df_work['Recording_Key'].isin(student_keys)]))
        if has_e1:
            subsets.append((
                '8 student-rated (excl. Expert 1)',
                df_work[df_work['Recording_Key'].isin(student_keys) & df_work['expert id'].ne(1)],
            ))

    agree_rows = []
    for subset_label, sub in subsets:
        for score_label, col in [
            ('Task 2 + Global (%)', 'Expert_Task2_Global_Percent'),
            ('Full Exam (%)', 'Expert_Full_Exam_Percent'),
        ]:
            mat = sub.pivot_table(index='Recording_Key', columns='expert id', values=col).to_numpy(dtype=float)
            agree_rows.append({
                'Score': score_label,
                'Subset': subset_label,
                'N recordings': int(sub['Recording_Key'].nunique()),
                'N ratings': int(len(sub)),
                'Krippendorff alpha (ordinal)': krippendorff_alpha_ordinal(mat),
                'Krippendorff alpha (interval)': _safe_interval_alpha(mat),
            })
    df_total_agreement = pd.DataFrame(agree_rows)

    rec_rows = []
    for rec_key, grp in df_work.groupby('Recording_Key'):
        row_rec = {
            'Recording': format_recording_label(rec_key, label_map),
            'In student set': rec_key in student_keys if student_keys else False,
            'N experts': len(grp),
            'Full Exam % mean': float(grp['Expert_Full_Exam_Percent'].mean()),
            'Full Exam % SD': float(grp['Expert_Full_Exam_Percent'].std(ddof=1)),
            'Task2+Global % mean': float(grp['Expert_Task2_Global_Percent'].mean()),
            'Task2+Global % SD': float(grp['Expert_Task2_Global_Percent'].std(ddof=1)),
        }
        if has_e1:
            e1_rows = grp[grp['expert id'].eq(1)]
            peer_rows = grp[grp['expert id'].ne(1)]
            row_rec['Expert 1 Full (/23)'] = float(e1_rows['Expert_Full_Exam_Total'].iloc[0]) if not e1_rows.empty else np.nan
            row_rec['Peers mean Full (/23)'] = float(peer_rows['Expert_Full_Exam_Total'].mean()) if not peer_rows.empty else np.nan
        rec_rows.append(row_rec)
    df_expert_recording_profiles = pd.DataFrame(rec_rows)
    df_expert_recording_profiles = df_expert_recording_profiles.iloc[
        sorted(range(len(df_expert_recording_profiles)),
               key=lambda idx: _label_sort_key(df_expert_recording_profiles.loc[idx, 'Recording']))
    ].reset_index(drop=True)

    print(f"Expert strictness across {df_work['expert id'].nunique()} raters (peer-adjusted vs. same-recording experts):")
    print(df_expert_strictness.to_string(index=False, float_format=lambda x: f'{x:.2f}'))
    print('\nExpert total-score inter-rater reliability (Krippendorff alpha):')
    print(df_total_agreement.to_string(index=False, float_format=lambda x: f'{x:.3f}'))
    print('\nRecording-level expert profiles (R1–R8 = student-rated; R9–R18 = expert-only):')
    print(df_expert_recording_profiles.to_string(index=False, float_format=lambda x: f'{x:.2f}'))

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(15, 6))
    strict_plot = df_expert_strictness.iloc[::-1].reset_index(drop=True)
    y_exp = np.arange(len(strict_plot))
    colors_exp = ['#D55E00' if val < 0 else '#009E73' for val in strict_plot['Peer-adj diff Full (/23)']]
    ax1.barh(y_exp, strict_plot['Peer-adj diff Full (/23)'], color=colors_exp, alpha=0.88)
    ax1.axvline(0, color='#333333', linewidth=1.0)
    for idx, row in strict_plot.iterrows():
        val = row['Peer-adj diff Full (/23)']
        offset = -0.08 if val < 0 else 0.08
        ha = 'right' if val < 0 else 'left'
        ax1.text(val + offset, idx, f"{val:+.2f} (n={int(row['N recordings'])})", va='center', ha=ha, fontsize=8.5)
    ax1.set_yticks(y_exp, [f"Expert {int(eid)}" for eid in strict_plot['Expert ID']])
    xlim_pad = max(strict_plot['Peer-adj diff Full (/23)'].abs().max() * 1.45, 2.5)
    ax1.set_xlim(-xlim_pad, xlim_pad)
    ax1.set_xlabel('Mean Full Exam difference vs. same-recording peers (points / 23)')
    ax1.set_title('Expert strictness vs. leniency (incomplete design)')

    ordered_recs = (
        df_expert_recording_profiles.sort_values(['Task2+Global % mean', 'Full Exam % mean'])
        .reset_index(drop=True)
    )
    y_rec = np.arange(len(ordered_recs))
    label_to_key = {
        format_recording_label(k, label_map): k
        for k in df_work['Recording_Key'].unique()
    }
    for idx, row in ordered_recs.iterrows():
        rec_key = label_to_key[row['Recording']]
        grp = df_work[df_work['Recording_Key'].eq(rec_key)]
        e1 = grp[grp['expert id'].eq(1)]['Expert_Task2_Global_Percent'].to_numpy(dtype=float)
        peers = grp[grp['expert id'].ne(1)]['Expert_Task2_Global_Percent'].to_numpy(dtype=float)
        ax2.scatter(peers, np.full_like(peers, idx, dtype=float), color='#7F7F7F', alpha=0.75, s=36, zorder=3)
        if len(e1):
            ax2.scatter(e1, np.full_like(e1, idx, dtype=float), color='#D55E00', marker='^', s=55, zorder=4)
        ax2.scatter(
            [row['Task2+Global % mean']], [idx],
            color='#0072B2' if row['In student set'] else '#222222',
            marker='D', s=44, zorder=5
        )
    y_labels = [
        f"{row['Recording']} *" if row['In student set'] else row['Recording']
        for _, row in ordered_recs.iterrows()
    ]
    ax2.set_yticks(y_rec, y_labels)
    ax2.set_xlim(25, 105)
    ax2.set_xlabel('Expert Task 2 + Global score (% of 14 max points)')
    ax2.set_title('Expert scores across all 18 recordings (* = student-rated)')
    from matplotlib.lines import Line2D
    legend_e2 = [
        Line2D([0], [0], color='#7F7F7F', marker='o', linestyle='none',
               label='Experts 2–11' if has_e1 else 'Individual experts'),
    ]
    if has_e1:
        legend_e2.append(Line2D([0], [0], color='#D55E00', marker='^', linestyle='none', label='Expert 1'))
    legend_e2.extend([
        Line2D([0], [0], color='#0072B2', marker='D', linestyle='none', label='Mean (student-rated)'),
        Line2D([0], [0], color='#222222', marker='D', linestyle='none', label='Mean (expert-only)'),
    ])
    ax2.legend(handles=legend_e2, loc='lower left', fontsize=8)

    fig.suptitle('Expert Rater Calibration and Recording-Level Score Distributions', y=1.01)
    fig.tight_layout()
    _save_figure(fig, output_dir / 'fig_expert_2_rater_strictness_and_recordings.pdf', dpi=150, bbox_inches='tight')
    plt.close(fig)
    return df_expert_strictness, df_total_agreement, df_expert_recording_profiles


def _criterion_contributions(df_sub, criteria_list):
    """Compute variance shares, corrected item-total correlations, alpha-if-deleted, and LOCO rank rho."""
    X = df_sub[criteria_list].to_numpy(dtype=float)
    total = X.sum(axis=1)
    var_total = total.var(ddof=0)
    rec_means_items = df_sub.groupby('Recording_Key')[criteria_list].mean()
    rec_total = rec_means_items.sum(axis=1)
    base_alpha = cronbach_alpha(df_sub[criteria_list])

    rows = []
    for idx, criterion in enumerate(criteria_list):
        col = X[:, idx]
        rest = total - col
        if col.std(ddof=0) > 0 and var_total > 0:
            cov_it = np.mean((col - col.mean()) * (total - total.mean()))
            var_share = float(cov_it / var_total * 100)
            corr_r = float(stats.pearsonr(col, rest).statistic) if rest.std(ddof=0) > 0 else np.nan
            corr_rho = float(stats.spearmanr(col, rest).statistic) if rest.std(ddof=0) > 0 else np.nan
        else:
            var_share = 0.0
            corr_r = np.nan
            corr_rho = np.nan
        remaining = [c for c in criteria_list if c != criterion]
        alpha_del = cronbach_alpha(df_sub[remaining])
        rec_rest = rec_total - rec_means_items[criterion]
        loco_rho = (
            float(stats.spearmanr(rec_total, rec_rest).statistic)
            if rec_rest.std(ddof=0) > 0 and rec_total.std(ddof=0) > 0
            else np.nan
        )
        rows.append({
            'Criterion': criterion,
            'Var share (%)': var_share,
            'Item-total r': corr_r,
            'Item-total rho': corr_rho,
            'Alpha if deleted': alpha_del,
            'LOCO rank rho': loco_rho,
            'Base alpha': base_alpha,
        })
    return pd.DataFrame(rows)


def expert_rubric_diagnostics(df_expert_ratings, label_map=None, output_dir=Path('outputs')):
    """Evaluate criterion contributions, inter-criterion correlations, and rubric recommendations."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    rec_means_full = df_expert_ratings.groupby('Recording_Key')['Expert_Full_Exam_Percent'].mean()
    outlier_key = str(rec_means_full.idxmin())
    outlier_label = format_recording_label(outlier_key, label_map)
    df_no_outlier = df_expert_ratings[df_expert_ratings['Recording_Key'].ne(outlier_key)].copy()

    def _merge_contrib(criteria_list, label):
        c_all = _criterion_contributions(df_expert_ratings, criteria_list)
        c_no = _criterion_contributions(df_no_outlier, criteria_list)
        merged = c_all[['Criterion', 'Var share (%)', 'Item-total r', 'Alpha if deleted', 'LOCO rank rho']].merge(
            c_no[['Criterion', 'Var share (%)', 'Item-total r', 'Alpha if deleted', 'LOCO rank rho']],
            on='Criterion',
            suffixes=(' [all 18]', f' [excl {outlier_label}]'),
        )
        rec_all_alpha = cronbach_alpha(df_expert_ratings.groupby('Recording_Key')[criteria_list].mean())
        rec_no_alpha = cronbach_alpha(df_no_outlier.groupby('Recording_Key')[criteria_list].mean())
        print(
            f'{label} Cronbach alpha: raw all-18={c_all["Base alpha"].iloc[0]:.3f} '
            f'(rec-mean={rec_all_alpha:.3f}); '
            f'excl. {outlier_label} raw={c_no["Base alpha"].iloc[0]:.3f} '
            f'(rec-mean={rec_no_alpha:.3f})'
        )
        print(merged.to_string(index=False, float_format=lambda x: f'{x:.3f}'))
        print()
        return merged

    df_contrib_full = _merge_contrib(EXPERT_CRITERIA, 'Full Exam (14 criteria)')
    df_contrib_t2g = _merge_contrib(EXPERT_SCORE_CRITERIA, 'Task 2 + Global (9 criteria)')

    const_criteria = [c for c in EXPERT_CRITERIA if df_expert_ratings[c].std(ddof=0) == 0]
    active_criteria = [c for c in EXPERT_CRITERIA if c not in const_criteria]
    if const_criteria:
        print(f'Zero-variance criteria excluded from correlation matrices: {const_criteria}')

    rec_means_all = df_expert_ratings.groupby('Recording_Key')[active_criteria].mean()
    rec_means_no = df_no_outlier.groupby('Recording_Key')[active_criteria].mean()
    corr_raw_rho = df_expert_ratings[active_criteria].corr(method='spearman')
    corr_raw_tau = df_expert_ratings[active_criteria].corr(method='kendall')
    corr_rec_all = rec_means_all.corr(method='spearman')
    corr_rec_no_outlier = rec_means_no.corr(method='spearman')

    n_exp_rows = len(df_expert_ratings)
    pair_rows = []
    for left, right in combinations(active_criteria, 2):
        rho_raw = float(corr_raw_rho.loc[left, right])
        tau_raw = float(corr_raw_tau.loc[left, right])
        rho_18 = float(corr_rec_all.loc[left, right])
        rho_17 = float(corr_rec_no_outlier.loc[left, right]) if (
            rec_means_no[left].std(ddof=0) > 0 and rec_means_no[right].std(ddof=0) > 0
        ) else np.nan
        if max(abs(rho_18), abs(rho_17) if np.isfinite(rho_17) else 0.0) >= 0.50:
            pair_rows.append({
                'Criterion A': left,
                'Criterion B': right,
                f'Raw rho (N={n_exp_rows})': rho_raw,
                f'Raw tau-b (N={n_exp_rows})': tau_raw,
                'Rec-mean rho (N=18)': rho_18,
                f'Rec-mean rho (N=17, excl {outlier_label})': rho_17,
            })
    df_top_pairs = pd.DataFrame(pair_rows)
    if not df_top_pairs.empty:
        df_top_pairs = df_top_pairs.sort_values(
            'Rec-mean rho (N=18)', key=lambda s: s.abs(), ascending=False
        ).reset_index(drop=True)
        print(f'Top inter-criterion pairs (|rec-mean rho| >= 0.50; all 18 vs. excl. {outlier_label}):')
        print(df_top_pairs.to_string(index=False, float_format=lambda x: f'{x:.3f}'))
        print()

    # Categorize criteria diagnostically; criterion removal was deferred per team agreement
    # because ceiling items likely act as pass/fail floor gates in a pre-selected A2 sample.
    rec_rows = []
    contrib_lookup = df_contrib_full.set_index('Criterion')
    e1_mask = df_expert_ratings['expert id'].eq(1)
    has_e1 = bool(e1_mask.any())
    other_mask = ~e1_mask
    for criterion in EXPERT_CRITERIA:
        values = df_expert_ratings[criterion]
        maximum = EXPERT_CRITERION_MAX[criterion]
        pct_max = float(values.eq(maximum).mean() * 100)
        sd_val = float(values.std(ddof=1))
        mat = df_expert_ratings.pivot_table(
            index='Recording_Key', columns='expert id', values=criterion
        ).to_numpy(dtype=float)
        alpha_val = krippendorff_alpha_ordinal(mat)
        var_18 = float(contrib_lookup.loc[criterion, 'Var share (%) [all 18]'])
        var_17 = float(contrib_lookup.loc[criterion, f'Var share (%) [excl {outlier_label}]'])
        e1_nonmax = int(df_expert_ratings.loc[e1_mask, criterion].lt(maximum).sum())
        other_nonmax = int(df_expert_ratings.loc[other_mask, criterion].lt(maximum).sum())

        alpha_str = f'{alpha_val:.2f}' if np.isfinite(alpha_val) else 'NaN'
        if sd_val == 0:
            action = 'Zero variance in sample (possible pass/fail floor gate)'
            rationale = (
                f'100% ceiling across all {n_exp_rows} ratings; likely a pass/fail gate in this '
                'pre-selected A2 sample rather than a redundant item'
            )
        elif pct_max >= 95.0 or var_17 == 0.0:
            action = 'Ceiling-bound in sample (possible pass/fail gate)'
            source = 'E1-only non-max' if (has_e1 and other_nonmax == 0) else 'near-ceiling'
            rationale = (
                f'{pct_max:.1f}% at max ({source}); {var_17:.1f}% variance excl. {outlier_label}; '
                'insufficient failing cases to evaluate discrimination'
            )
        elif pct_max >= 85.0:
            action = 'High ceiling; monitor reliability'
            rationale = (
                f'{pct_max:.1f}% at max; {var_17:.1f}% var share excl. {outlier_label}; '
                f'alpha={alpha_str}'
            )
        elif np.isfinite(alpha_val) and alpha_val < 0.30:
            action = 'Core discriminator — prioritize rater/descriptor calibration'
            rationale = (
                f'Major discriminator ({var_17:.1f}% var share excl. {outlier_label}) '
                f'with low inter-rater alpha ({alpha_str})'
            )
        else:
            action = 'Active discriminator'
            rationale = (
                f'Active discriminator ({var_17:.1f}% var share excl. {outlier_label}); '
                f'alpha={alpha_str}'
            )

        rec_rows.append({
            'Criterion': criterion,
            'Max': maximum,
            '% at max': pct_max,
            'E1/Others non-max': f'{e1_nonmax}/{other_nonmax}',
            'Alpha ord': alpha_val,
            'Var % (18)': var_18,
            f'Var % (excl {outlier_label})': var_17,
            'Diagnostic status': action,
            'Rationale': rationale,
        })
    df_recommendations = pd.DataFrame(rec_rows)
    print('Expert rubric diagnostic summary (criterion removal deferred per team agreement):')
    print(df_recommendations.to_string(index=False, float_format=lambda x: f'{x:.2f}'))

    # Figure E3: Variance shares with vs without outlier
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(15, 6.5))
    for ax, df_c, title in [
        (ax1, df_contrib_full, 'Full Exam (14 criteria)'),
        (ax2, df_contrib_t2g, 'Task 2 + Global (9 criteria)'),
    ]:
        plot_c = df_c.iloc[::-1].reset_index(drop=True)
        y = np.arange(len(plot_c))
        h = 0.38
        c_all_col = 'Var share (%) [all 18]'
        c_no_col = f'Var share (%) [excl {outlier_label}]'
        ax.barh(y + h / 2, plot_c[c_all_col], height=h, color='#56B4E9', label='All 18 recordings')
        ax.barh(y - h / 2, plot_c[c_no_col], height=h, color='#E69F00', label=f'Excl. {outlier_label} (17 recs)')
        ax.set_yticks(y, plot_c['Criterion'])
        ax.set_xlabel('Share of total score variance (%)')
        ax.set_title(title)
        ax.legend(loc='lower right', fontsize=8.5)
    fig.suptitle(f'Criterion Variance Contributions to Expert Total Score (Sensitivity to {outlier_label})', y=1.01)
    fig.tight_layout()
    _save_figure(fig, output_dir / 'fig_expert_3_variance_contribution.pdf', dpi=150, bbox_inches='tight')
    plt.close(fig)

    # Figure E4: Correlation heatmaps (N=18 vs N=17 excl outlier)
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(16, 7), sharey=True)
    boundaries = []
    for idx in range(1, len(active_criteria)):
        if EXPERT_CRITERION_SCOPE[active_criteria[idx]] != EXPERT_CRITERION_SCOPE[active_criteria[idx - 1]]:
            boundaries.append(idx - 0.5)

    for ax, corr_mat, title in [
        (ax1, corr_rec_all, 'Recording-mean Spearman rho (all 18 recordings)'),
        (ax2, corr_rec_no_outlier, f'Recording-mean Spearman rho (17 recs, excl. {outlier_label})'),
    ]:
        arr = corr_mat.to_numpy(dtype=float)
        masked = np.ma.masked_invalid(arr)
        cmap = plt.get_cmap('coolwarm').copy()
        cmap.set_bad(color='#EEEEEE')
        im = ax.imshow(masked, vmin=-1, vmax=1, cmap=cmap, aspect='auto')
        ax.set_xticks(range(len(active_criteria)), active_criteria, rotation=45, ha='right', fontsize=8)
        ax.set_yticks(range(len(active_criteria)), active_criteria, fontsize=8.5)
        for b in boundaries:
            ax.axhline(b, color='black', linewidth=1.2)
            ax.axvline(b, color='black', linewidth=1.2)
        for r in range(arr.shape[0]):
            for c in range(arr.shape[1]):
                val = arr[r, c]
                if np.isfinite(val):
                    txt_color = 'white' if abs(val) > 0.6 else 'black'
                    ax.text(c, r, f'{val:.2f}', ha='center', va='center', fontsize=7, color=txt_color)
                else:
                    ax.text(c, r, 'const', ha='center', va='center', fontsize=6.5, color='#555555')
        ax.set_title(title)
    cbar = fig.colorbar(im, ax=[ax1, ax2], fraction=0.02, pad=0.02)
    cbar.set_label('Spearman rho')
    fig.suptitle('Expert Inter-Criterion Correlations (Zero-Variance Task1: Personal info Excluded)', y=1.02)
    _save_figure(fig, output_dir / 'fig_expert_4_criterion_correlations.pdf', dpi=150, bbox_inches='tight')
    plt.close(fig)

    return df_contrib_full, df_contrib_t2g, corr_rec_all, corr_rec_no_outlier, df_recommendations


def student_expert_detailed_alignment(
    df_ratings, df_expert_ratings, label_map=None, output_dir=Path('outputs'),
    n_boot=2000, seed=42,
):
    """Correlate student domains with expert subscores and individual criteria, and compare disagreement."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    df_stu = df_ratings.copy()
    df_stu['Recording_Key'] = df_stu['Recording'].map(recording_key)
    student_means = df_stu.groupby('Recording_Key')[DOMAINS].mean()
    student_keys = student_means.index.tolist()

    df_exp8 = df_expert_ratings[df_expert_ratings['Recording_Key'].isin(student_keys)].copy()
    summary_cols = [
        ('Expert Task 2 + Global (%)', 'Expert_Task2_Global_Percent'),
        ('Expert Full Exam (%)', 'Expert_Full_Exam_Percent'),
        ('Expert Task-only T1–3 (%)', 'Expert_Task_Only_Percent'),
        ('Expert Global-only (%)', 'Expert_Global_Only_Percent'),
        ('Expert Task 2 only (%)', 'Expert_Task2_Only_Percent'),
    ]
    exp_means = df_exp8.groupby('Recording_Key')[
        [col for _, col in summary_cols] + EXPERT_CRITERIA
    ].mean().reindex(student_keys)

    rng = np.random.default_rng(seed)

    def _corr_with_boot_ci(x, y):
        valid = np.isfinite(x) & np.isfinite(y)
        x_v, y_v = x[valid], y[valid]
        if len(x_v) < 2 or np.unique(x_v).size <= 1 or np.unique(y_v).size <= 1:
            return np.nan, 'NaN', np.nan, 'NaN'
        tau = float(stats.kendalltau(x_v, y_v, variant='b').statistic)
        rho = float(stats.spearmanr(x_v, y_v).statistic)
        boot_tau, boot_rho = [], []
        for _ in range(n_boot):
            indices = rng.choice(len(x_v), len(x_v), replace=True)
            xb, yb = x_v[indices], y_v[indices]
            if np.unique(xb).size > 1 and np.unique(yb).size > 1:
                boot_tau.append(stats.kendalltau(xb, yb, variant='b').statistic)
                boot_rho.append(stats.spearmanr(xb, yb).statistic)
        tau_ci_str = (
            f'[{np.nanpercentile(boot_tau, 2.5):.3f}, {np.nanpercentile(boot_tau, 97.5):.3f}]'
            if boot_tau else 'NaN'
        )
        rho_ci_str = (
            f'[{np.nanpercentile(boot_rho, 2.5):.3f}, {np.nanpercentile(boot_rho, 97.5):.3f}]'
            if boot_rho else 'NaN'
        )
        return tau, tau_ci_str, rho, rho_ci_str

    rows = []
    # Summary subscores
    for label, col in summary_cols:
        y = exp_means[col].to_numpy(dtype=float)
        row = {
            'Expert Measure': label,
            'Group': 'Summary',
            'Rec SD (N=8)': float(np.std(y, ddof=1)),
            'N recs < max': np.nan,
            'Status': 'Active',
        }
        for domain in DOMAINS:
            x = student_means[domain].to_numpy(dtype=float)
            tau, tau_ci, rho, rho_ci = _corr_with_boot_ci(x, y)
            row[f'{DOMAIN_LABELS[domain]} tau-b'] = tau
            row[f'{DOMAIN_LABELS[domain]} tau-b 95% CI'] = tau_ci
            row[f'{DOMAIN_LABELS[domain]} rho'] = rho
            row[f'{DOMAIN_LABELS[domain]} rho 95% CI'] = rho_ci
        rows.append(row)

    # Individual expert criteria
    for criterion in EXPERT_CRITERIA:
        maximum = EXPERT_CRITERION_MAX[criterion]
        n_below = int(exp_means[criterion].lt(maximum).sum())
        if n_below == 0:
            status = 'Constant'
        elif n_below == 1:
            status = 'Degenerate (1/8 < max)'
        else:
            status = 'Active'
        y = exp_means[criterion].to_numpy(dtype=float)
        group = 'Task2+Global' if criterion in EXPERT_SCORE_CRITERIA else 'Task1/3'
        row = {
            'Expert Measure': criterion,
            'Group': group,
            'Rec SD (N=8)': float(np.std(y, ddof=1)),
            'N recs < max': n_below,
            'Status': status,
        }
        for domain in DOMAINS:
            if n_below == 0:
                row[f'{DOMAIN_LABELS[domain]} tau-b'] = np.nan
                row[f'{DOMAIN_LABELS[domain]} tau-b 95% CI'] = 'NaN'
                row[f'{DOMAIN_LABELS[domain]} rho'] = np.nan
                row[f'{DOMAIN_LABELS[domain]} rho 95% CI'] = 'NaN'
            else:
                x = student_means[domain].to_numpy(dtype=float)
                tau, tau_ci, rho, rho_ci = _corr_with_boot_ci(x, y)
                row[f'{DOMAIN_LABELS[domain]} tau-b'] = tau
                row[f'{DOMAIN_LABELS[domain]} tau-b 95% CI'] = tau_ci
                row[f'{DOMAIN_LABELS[domain]} rho'] = rho
                row[f'{DOMAIN_LABELS[domain]} rho 95% CI'] = rho_ci
        rows.append(row)

    df_detail_alignment = pd.DataFrame(rows)
    print(
        'Detailed student–expert criterion alignment (N = 8 overlapping recordings; '
        f'{n_boot}-resample recording-bootstrap 95% CIs added per team call due to N=8 and coarse 0–1/0–2 expert scales):'
    )
    print(df_detail_alignment.to_string(index=False, float_format=lambda x: f'{x:.3f}'))

    # Disagreement comparison across the 8 recordings
    stu_sd = df_stu.groupby('Recording_Key')[DOMAINS].std(ddof=1).reindex(student_keys)
    exp_t2g_sd = df_exp8.groupby('Recording_Key')['Expert_Task2_Global_Percent'].std(ddof=1).reindex(student_keys)
    exp_t2g_rng = (
        df_exp8.groupby('Recording_Key')['Expert_Task2_Global_Percent'].max()
        - df_exp8.groupby('Recording_Key')['Expert_Task2_Global_Percent'].min()
    ).reindex(student_keys)
    exp_full_sd = df_exp8.groupby('Recording_Key')['Expert_Full_Exam_Percent'].std(ddof=1).reindex(student_keys)

    has_e1 = bool(df_exp8['expert id'].eq(1).any())
    disagree_dict = {
        'Recording': [format_recording_label(k, label_map) for k in student_keys],
        'Stu Comprehensibility SD': stu_sd['Comprehensibility'].to_numpy(),
        'Stu Foreign accent SD': stu_sd['Foreign_Accent'].to_numpy(),
        'Stu Overall prof SD': stu_sd['Overall_Proficiency'].to_numpy(),
        'Stu Mean SD': stu_sd.mean(axis=1).to_numpy(),
        'Exp T2+G SD (all)': exp_t2g_sd.to_numpy(),
        'Exp T2+G range (all)': exp_t2g_rng.to_numpy(),
        'Exp Full SD (all)': exp_full_sd.to_numpy(),
    }
    exp_disp_cols = ['Exp T2+G SD (all)', 'Exp Full SD (all)']
    if has_e1:
        df_exp8_no1 = df_exp8[df_exp8['expert id'].ne(1)]
        exp_t2g_sd_no1 = df_exp8_no1.groupby('Recording_Key')['Expert_Task2_Global_Percent'].std(ddof=1).reindex(student_keys)
        exp_full_sd_no1 = df_exp8_no1.groupby('Recording_Key')['Expert_Full_Exam_Percent'].std(ddof=1).reindex(student_keys)
        disagree_dict['Exp T2+G SD (excl E1)'] = exp_t2g_sd_no1.to_numpy()
        disagree_dict['Exp Full SD (excl E1)'] = exp_full_sd_no1.to_numpy()
        exp_disp_cols.extend(['Exp T2+G SD (excl E1)', 'Exp Full SD (excl E1)'])

    df_disagreement_comp = pd.DataFrame(disagree_dict).iloc[
        sorted(range(len(student_keys)), key=lambda i: _label_sort_key(format_recording_label(student_keys[i], label_map)))
    ].reset_index(drop=True)

    print('\nRecording-level student vs. expert disagreement (N = 8):')
    print(df_disagreement_comp.to_string(index=False, float_format=lambda x: f'{x:.2f}'))

    disp_corr_rows = []
    for stu_col in ['Stu Comprehensibility SD', 'Stu Foreign accent SD', 'Stu Overall prof SD']:
        for exp_col in exp_disp_cols:
            disp_corr_rows.append({
                'Student SD': stu_col,
                'Expert SD': exp_col,
                'Spearman rho': float(stats.spearmanr(df_disagreement_comp[stu_col], df_disagreement_comp[exp_col]).statistic),
                'Kendall tau-b': float(stats.kendalltau(df_disagreement_comp[stu_col], df_disagreement_comp[exp_col], variant='b').statistic),
            })
    df_disp_corrs = pd.DataFrame(disp_corr_rows)
    print('\nRank correlations between student SD and expert SD across the 8 recordings:')
    print(df_disp_corrs.to_string(index=False, float_format=lambda x: f'{x:.3f}'))

    # Heatmap of Spearman rho across summary scores & 14 individual criteria
    rho_cols = [f'{DOMAIN_LABELS[d]} rho' for d in DOMAINS]
    heat = df_detail_alignment[rho_cols].to_numpy(dtype=float)
    row_labels = df_detail_alignment['Expert Measure'].tolist()
    statuses = df_detail_alignment['Status'].tolist()

    fig, ax = plt.subplots(figsize=(9, 10))
    masked_heat = np.ma.masked_invalid(heat)
    cmap = plt.get_cmap('RdYlBu_r').copy()
    cmap.set_bad(color='#EEEEEE')
    im = ax.imshow(masked_heat, vmin=-1, vmax=1, cmap=cmap, aspect='auto')
    ax.set_xticks(range(len(DOMAINS)), [DOMAIN_LABELS[d] for d in DOMAINS], fontsize=10)
    ax.set_yticks(range(len(row_labels)), row_labels, fontsize=9)
    ax.axhline(4.5, color='black', linewidth=1.5)
    for r_idx, status in enumerate(statuses):
        for c_idx in range(len(DOMAINS)):
            val = heat[r_idx, c_idx]
            if not np.isfinite(val):
                ax.text(c_idx, r_idx, 'const.', ha='center', va='center', fontsize=8.5, color='#555555')
            else:
                suffix = ' *(1/8)' if status.startswith('Degenerate') else ''
                txt_color = 'white' if abs(val) > 0.65 else 'black'
                ax.text(c_idx, r_idx, f'{val:.2f}{suffix}', ha='center', va='center', fontsize=8.5, color=txt_color)
    fig.colorbar(im, ax=ax, label='Spearman rho (N = 8 recordings)')
    ax.set_title('Student Domains vs. Expert Summary Scores and Individual Criteria')
    if any(str(s).startswith('Degenerate') for s in statuses):
        note_txt = (
            '*(1/8): Criterion is at rubric max for 7/8 recordings and dips only on one recording '
            + ('(driven by Expert 1); ' if has_e1 else '; ')
            + 'identical rho = 0.58 is a ceiling artifact.'
        )
        fig.text(0.5, -0.01, note_txt, ha='center', fontsize=8.5, style='italic')
    fig.tight_layout()
    _save_figure(fig, output_dir / 'fig_step6_student_expert_criteria.pdf', dpi=150, bbox_inches='tight')
    plt.close(fig)

    # Disagreement comparison plot
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13, 5))
    x_pos = np.arange(len(df_disagreement_comp))
    if has_e1:
        w = 0.36
        ax1.bar(
            x_pos - w / 2, df_disagreement_comp['Exp T2+G SD (all)'], width=w,
            color='#D55E00', alpha=0.85, label='Expert T2+G SD (all experts)'
        )
        ax1.bar(
            x_pos + w / 2, df_disagreement_comp['Exp T2+G SD (excl E1)'], width=w,
            color='#56B4E9', alpha=0.85, label='Expert T2+G SD (excl. Expert 1)'
        )
    else:
        ax1.bar(
            x_pos, df_disagreement_comp['Exp T2+G SD (all)'], width=0.52,
            color='#56B4E9', alpha=0.85, label='Expert T2+G SD (filtered panel)'
        )
    ax1.set_xticks(x_pos, df_disagreement_comp['Recording'])
    ax1.set_ylabel('Expert Task 2 + Global SD (% pts)')
    ax1.set_title('Per-recording expert vs. student disagreement')
    ax1_twin = ax1.twinx()
    ax1_twin.plot(
        x_pos, df_disagreement_comp['Stu Overall prof SD'],
        color='#009E73', marker='o', linewidth=2, label='Student Overall prof SD (1–10)'
    )
    ax1_twin.set_ylabel('Student Overall proficiency SD (1–10)')
    h1, l1 = ax1.get_legend_handles_labels()
    h2, l2 = ax1_twin.get_legend_handles_labels()
    ax1.legend(h1 + h2, l1 + l2, loc='upper right', fontsize=8)

    ax2.scatter(
        df_disagreement_comp['Stu Overall prof SD'],
        df_disagreement_comp['Exp T2+G SD (all)'],
        color='#D55E00' if has_e1 else '#0072B2',
        s=60, label='All experts' if has_e1 else 'Filtered panel'
    )
    if has_e1:
        ax2.scatter(
            df_disagreement_comp['Stu Overall prof SD'],
            df_disagreement_comp['Exp T2+G SD (excl E1)'],
            color='#0072B2', marker='^', s=60, label='Excl. Expert 1'
        )
    for _, row in df_disagreement_comp.iterrows():
        ax2.annotate(
            row['Recording'],
            (row['Stu Overall prof SD'], row['Exp T2+G SD (all)']),
            xytext=(5, 4), textcoords='offset points', fontsize=8,
            color='#D55E00' if has_e1 else '#0072B2'
        )
        if has_e1:
            ax2.annotate(
                row['Recording'],
                (row['Stu Overall prof SD'], row['Exp T2+G SD (excl E1)']),
                xytext=(5, -9), textcoords='offset points', fontsize=8, color='#0072B2'
            )
    ax2.set_xlabel('Student Overall proficiency SD (1–10)')
    ax2.set_ylabel('Expert Task 2 + Global SD (% pts)')
    ax2.set_title('Student vs. expert dispersion across 8 recordings')
    ax2.legend(loc='upper right', fontsize=8.5)

    fig.tight_layout()
    _save_figure(fig, output_dir / 'fig_step6_student_vs_expert_disagreement.pdf', dpi=150, bbox_inches='tight')
    plt.close(fig)

    return df_detail_alignment, df_disagreement_comp


def student_aggregate_summary(df_ratings):
    """Print overall student descriptive statistics across all ratings and across recording means."""
    z_df = df_ratings.copy()
    for domain in DOMAINS:
        z_df[f'{domain}_Z'] = z_df.groupby('Rater')[domain].transform(
            lambda s: (s - s.mean()) / s.std(ddof=0) if s.std(ddof=0) > 0 else 0.0
        )

    overall_rows = []
    rec_summary_rows = []
    rec_means = z_df.groupby('Recording')[DOMAINS].mean()
    rec_z_means = z_df.groupby('Recording')[[f'{d}_Z' for d in DOMAINS]].mean()
    for domain in DOMAINS:
        vals = pd.to_numeric(df_ratings[domain], errors='coerce').dropna()
        q25 = float(vals.quantile(0.25))
        q75 = float(vals.quantile(0.75))
        overall_rows.append({
            'Criterion': DOMAIN_LABELS[domain],
            'N': int(len(vals)),
            'Mean': float(vals.mean()),
            'SD': float(vals.std(ddof=1)),
            'Median': float(vals.median()),
            'Q25': q25,
            'Q75': q75,
            'IQR': q75 - q25,
            'Min': float(vals.min()),
            'Max': float(vals.max()),
        })
        rm = rec_means[domain]
        rz = rec_z_means[f'{domain}_Z']
        rec_summary_rows.append({
            'Criterion': DOMAIN_LABELS[domain],
            'Mean of rec means': float(rm.mean()),
            'SD of rec means': float(rm.std(ddof=1)),
            'Min rec mean': float(rm.min()),
            'Max rec mean': float(rm.max()),
            'Min rec Z-mean': float(rz.min()),
            'Max rec Z-mean': float(rz.max()),
        })

    df_overall_student = pd.DataFrame(overall_rows)
    df_rec_summary = pd.DataFrame(rec_summary_rows)
    print(
        f'Overall Student Descriptive Statistics Across All Recordings '
        f'(N = {df_ratings["Rater"].nunique()} raters × {df_ratings["Recording"].nunique()} recordings '
        f'= {len(df_ratings)} rating rows):'
    )
    print(df_overall_student.to_string(index=False, float_format=lambda x: f'{x:.2f}'))
    print('\nSummary Across the 8 Recording Means & Standardized Z-Scores:')
    print(df_rec_summary.to_string(index=False, float_format=lambda x: f'{x:.2f}'))
    return df_overall_student, df_rec_summary


def _robust_modified_z(series):
    vals = np.asarray(series, dtype=float)
    med = np.nanmedian(vals)
    mad = np.nanmedian(np.abs(vals - med))
    if mad > 0:
        return 0.6745 * (vals - med) / mad
    sd = np.nanstd(vals, ddof=1)
    if sd > 0:
        return (vals - np.nanmean(vals)) / sd
    return np.zeros_like(vals)


def expert_outlier_detection(
    df_expert_ratings, label_map=None, output_dir=Path('outputs'), mad_z_threshold=2.5
):
    """Detect systematic outlier expert raters via leave-one-out peer deviations and alpha sensitivity."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    df_work = df_expert_ratings.copy()

    peer_diff_t2g = pd.Series(index=df_work.index, dtype=float)
    peer_diff_full = pd.Series(index=df_work.index, dtype=float)
    peer_mean_t2g = pd.Series(index=df_work.index, dtype=float)
    for _, grp in df_work.groupby('Recording_Key'):
        for idx, row in grp.iterrows():
            peers = grp[grp['expert id'].ne(row['expert id'])]
            if not peers.empty:
                pt2g = float(peers['Expert_Task2_Global_Total'].mean())
                pfull = float(peers['Expert_Full_Exam_Total'].mean())
                peer_mean_t2g.loc[idx] = pt2g
                peer_diff_t2g.loc[idx] = float(row['Expert_Task2_Global_Total']) - pt2g
                peer_diff_full.loc[idx] = float(row['Expert_Full_Exam_Total']) - pfull
    df_work['Peer_diff_t2g'] = peer_diff_t2g
    df_work['Peer_diff_full'] = peer_diff_full
    df_work['Peer_mean_t2g'] = peer_mean_t2g

    base_mat_t2g = df_work.pivot_table(
        index='Recording_Key', columns='expert id', values='Expert_Task2_Global_Percent'
    ).to_numpy(dtype=float)
    base_mat_full = df_work.pivot_table(
        index='Recording_Key', columns='expert id', values='Expert_Full_Exam_Percent'
    ).to_numpy(dtype=float)
    base_alpha_t2g = krippendorff_alpha_ordinal(base_mat_t2g)
    base_alpha_full = krippendorff_alpha_ordinal(base_mat_full)

    # Per-criterion peer deviations & sole-dissenter diagnostics
    crit_dev_rows = []
    for criterion in EXPERT_CRITERIA:
        maximum = EXPERT_CRITERION_MAX[criterion]
        mat_all_c = df_work.pivot_table(
            index='Recording_Key', columns='expert id', values=criterion
        ).to_numpy(dtype=float)
        base_alpha_c = krippendorff_alpha_ordinal(mat_all_c)

        per_exp = {int(eid): {'diffs': [], 'disagree': 0, 'sole_dissent': 0, 'n': 0}
                   for eid in df_work['expert id'].unique()}
        for _, grp in df_work.groupby('Recording_Key'):
            for _, row in grp.iterrows():
                eid = int(row['expert id'])
                peers = grp[grp['expert id'].ne(eid)][criterion].to_numpy(dtype=float)
                val = float(row[criterion])
                per_exp[eid]['n'] += 1
                if len(peers):
                    per_exp[eid]['diffs'].append(val - float(np.mean(peers)))
                    if val != float(np.median(peers)):
                        per_exp[eid]['disagree'] += 1
                    if np.unique(peers).size == 1 and val != peers[0]:
                        per_exp[eid]['sole_dissent'] += 1

        for eid, stats_dict in per_exp.items():
            mat_no_e = df_work[df_work['expert id'].ne(eid)].pivot_table(
                index='Recording_Key', columns='expert id', values=criterion
            ).to_numpy(dtype=float)
            alpha_no_e = krippendorff_alpha_ordinal(mat_no_e)
            delta_alpha_c = (
                alpha_no_e - base_alpha_c
                if np.isfinite(alpha_no_e) and np.isfinite(base_alpha_c)
                else np.nan
            )
            diffs_arr = np.asarray(stats_dict['diffs'], dtype=float)
            n_rated = stats_dict['n']
            crit_dev_rows.append({
                'Expert ID': eid,
                'Criterion': criterion,
                'N rated': n_rated,
                'Mean peer diff': float(np.mean(diffs_arr)) if len(diffs_arr) else np.nan,
                'Norm peer diff (/max)': float(np.mean(diffs_arr) / maximum) if len(diffs_arr) else np.nan,
                'Disagree rate (%)': float(100.0 * stats_dict['disagree'] / n_rated) if n_rated else np.nan,
                'Sole dissent count': int(stats_dict['sole_dissent']),
                'Delta alpha_ord': delta_alpha_c,
            })

    df_criterion_deviations = pd.DataFrame(crit_dev_rows)
    sole_by_expert = df_criterion_deviations.groupby('Expert ID').agg(
        sole_total=('Sole dissent count', 'sum'),
        criteria_with_sole=('Sole dissent count', lambda s: int((s > 0).sum())),
    )

    expert_rows = []
    for expert_id, grp in df_work.groupby('expert id'):
        eid = int(expert_id)
        d_t2g = grp['Peer_diff_t2g'].dropna().to_numpy(dtype=float)
        d_full = grp['Peer_diff_full'].dropna().to_numpy(dtype=float)
        if len(grp) >= 3 and grp['Expert_Task2_Global_Total'].nunique() > 1 and grp['Peer_mean_t2g'].nunique() > 1:
            peer_rho = float(stats.spearmanr(grp['Expert_Task2_Global_Total'], grp['Peer_mean_t2g']).statistic)
        else:
            peer_rho = np.nan

        sub_no_e = df_work[df_work['expert id'].ne(eid)]
        alpha_no_t2g = krippendorff_alpha_ordinal(
            sub_no_e.pivot_table(index='Recording_Key', columns='expert id', values='Expert_Task2_Global_Percent').to_numpy(dtype=float)
        )
        alpha_no_full = krippendorff_alpha_ordinal(
            sub_no_e.pivot_table(index='Recording_Key', columns='expert id', values='Expert_Full_Exam_Percent').to_numpy(dtype=float)
        )
        expert_rows.append({
            'Expert ID': eid,
            'N recordings': int(len(grp)),
            'Bias T2+G (/14)': float(np.mean(d_t2g)),
            'MAD T2+G (/14)': float(np.mean(np.abs(d_t2g))),
            'RMSE T2+G (/14)': float(np.sqrt(np.mean(d_t2g ** 2))),
            'Bias Full (/23)': float(np.mean(d_full)),
            'MAD Full (/23)': float(np.mean(np.abs(d_full))),
            'Peer Spearman r (T2+G)': peer_rho,
            'Delta alpha_ord T2+G': float(alpha_no_t2g - base_alpha_t2g),
            'Delta alpha_ord Full': float(alpha_no_full - base_alpha_full),
            'Sole-dissenter total': int(sole_by_expert.loc[eid, 'sole_total']),
            'Sole-dissent / rec': float(sole_by_expert.loc[eid, 'sole_total'] / len(grp)),
            'Criteria w/ sole dissent': int(sole_by_expert.loc[eid, 'criteria_with_sole']),
        })

    df_outlier_summary = pd.DataFrame(expert_rows)
    df_outlier_summary['Mod Z (MAD T2+G)'] = _robust_modified_z(df_outlier_summary['MAD T2+G (/14)'])
    df_outlier_summary['Mod Z (|Bias| Full)'] = _robust_modified_z(df_outlier_summary['Bias Full (/23)'].abs())
    df_outlier_summary['Mod Z (Sole-dissent/rec)'] = _robust_modified_z(df_outlier_summary['Sole-dissent / rec'])
    df_outlier_summary['Outlier flag'] = (
        df_outlier_summary['Mod Z (MAD T2+G)'].gt(mad_z_threshold)
        | df_outlier_summary['Mod Z (|Bias| Full)'].gt(mad_z_threshold)
        | df_outlier_summary['Mod Z (Sole-dissent/rec)'].gt(3.5)
    )
    df_outlier_summary = df_outlier_summary.sort_values(
        ['Outlier flag', 'MAD T2+G (/14)'], ascending=[False, False]
    ).reset_index(drop=True)

    flagged_experts = [int(x) for x in df_outlier_summary.loc[df_outlier_summary['Outlier flag'], 'Expert ID']]

    print(
        f'Expert Outlier Detection ({len(df_outlier_summary)} experts, {len(df_work)} ratings; '
        f'baseline ordinal alpha T2+G={base_alpha_t2g:.3f}, Full={base_alpha_full:.3f}):'
    )
    print(df_outlier_summary.to_string(index=False, float_format=lambda x: f'{x:.3f}'))

    if flagged_experts:
        print(f'\nFlagged outlier expert(s): {flagged_experts}')
        for eid in flagged_experts:
            sub_c = df_criterion_deviations[
                df_criterion_deviations['Expert ID'].eq(eid)
            ].sort_values(['Sole dissent count', 'Disagree rate (%)'], ascending=False)
            print(f'\nPer-criterion deviation breakdown for flagged Expert {eid}:')
            print(sub_c[[
                'Criterion', 'N rated', 'Mean peer diff', 'Disagree rate (%)',
                'Sole dissent count', 'Delta alpha_ord'
            ]].to_string(index=False, float_format=lambda x: f'{x:.3f}'))
    else:
        print('\nNo experts exceeded the outlier detection thresholds.')

    secondary = df_outlier_summary[
        (~df_outlier_summary['Outlier flag'])
        & (
            df_outlier_summary['Peer Spearman r (T2+G)'].lt(0)
            | df_outlier_summary['Delta alpha_ord T2+G'].ge(0.08)
        )
    ]
    if not secondary.empty:
        sec_ids = [int(x) for x in secondary['Expert ID']]
        print('\nSecondary Diagnostic Note (non-flagged experts with negative peer correlation or large alpha gain):')
        for _, srow in secondary.iterrows():
            print(
                f"  - Expert {int(srow['Expert ID'])} (n={int(srow['N recordings'])}): "
                f"lenient/positive bias T2+G={srow['Bias T2+G (/14)']:+.2f}/14, Full={srow['Bias Full (/23)']:+.2f}/23, "
                f"Peer Spearman r={srow['Peer Spearman r (T2+G)']:.3f}, "
                f"Delta alpha_ord T2+G={srow['Delta alpha_ord T2+G']:+.3f} "
                f"(only {int(srow['Sole-dissenter total'])} sole dissent)."
            )
        both_excl = sorted(set(flagged_experts) | set(sec_ids))
        sub_both = df_work[~df_work['expert id'].isin(both_excl)]
        a_both_t2g = krippendorff_alpha_ordinal(
            sub_both.pivot_table(index='Recording_Key', columns='expert id', values='Expert_Task2_Global_Percent').to_numpy(dtype=float)
        )
        a_both_full = krippendorff_alpha_ordinal(
            sub_both.pivot_table(index='Recording_Key', columns='expert id', values='Expert_Full_Exam_Percent').to_numpy(dtype=float)
        )
        print(
            f"  - Sensitivity check excluding both {both_excl}: "
            f"alpha_ord T2+G={a_both_t2g:.3f} (vs. {base_alpha_t2g:.3f}), "
            f"Full={a_both_full:.3f} (vs. {base_alpha_full:.3f})."
        )

    def _lmm_subset_row(sub_df, excl_label):
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')
            comp_t2g = _fit_lmm_variance_components(
                sub_df[['Recording', 'expert id', 'Expert_Task2_Global_Percent']].rename(
                    columns={'Recording': 'recording_id', 'expert id': 'rater_id', 'Expert_Task2_Global_Percent': 'score'}
                ),
                f'Experts ({excl_label})',
            )
            comp_full = _fit_lmm_variance_components(
                sub_df[['Recording', 'expert id', 'Expert_Full_Exam_Percent']].rename(
                    columns={'Recording': 'recording_id', 'expert id': 'rater_id', 'Expert_Full_Exam_Percent': 'score'}
                ),
                f'Experts Full ({excl_label})',
            )
        sp, ra, er = comp_t2g['sigma2_speaker'], comp_t2g['sigma2_rater'], comp_t2g['sigma2_error']
        sp_f, ra_f, er_f = comp_full['sigma2_speaker'], comp_full['sigma2_rater'], comp_full['sigma2_error']
        mat_s = sub_df.pivot_table(index='Recording_Key', columns='expert id', values='Expert_Task2_Global_Percent').to_numpy(dtype=float)
        return {
            'Excluded': excl_label,
            'N ratings': int(len(sub_df)),
            'min_k': int(sub_df.groupby('Recording_Key')['expert id'].nunique().min()),
            'sigma2_speaker': sp,
            'sigma2_rater': ra,
            'sigma2_error': er,
            'ICC(2,1)': sp / (sp + ra + er),
            'ICC(2,3)': sp / (sp + (ra + er) / 3.0),
            'ICC(2,4)': sp / (sp + (ra + er) / 4.0),
            'Full ICC(2,1)': sp_f / (sp_f + ra_f + er_f),
            'alpha_ord T2+G': krippendorff_alpha_ordinal(mat_s),
        }

    base_lmm = _lmm_subset_row(df_work, f"None (all {df_work['expert id'].nunique()})")
    loo_rows = [base_lmm] + [
        _lmm_subset_row(df_work[df_work['expert id'].ne(eid)], f'Excl. Expert {int(eid)}')
        for eid in sorted(df_work['expert id'].unique())
    ]
    df_lmm_loo = pd.DataFrame(loo_rows)
    df_lmm_loo['Delta ICC(2,1)'] = df_lmm_loo['ICC(2,1)'] - base_lmm['ICC(2,1)']
    df_lmm_loo['Delta Full ICC(2,1)'] = df_lmm_loo['Full ICC(2,1)'] - base_lmm['Full ICC(2,1)']
    df_lmm_loo = df_lmm_loo.sort_values('ICC(2,1)', ascending=False).reset_index(drop=True)
    print('\nLeave-One-Expert-Out REML LMM ICC(2,k) Sensitivity (Task 2 + Global % and Full Exam %):')
    print(df_lmm_loo[[
        'Excluded', 'N ratings', 'min_k', 'sigma2_speaker', 'sigma2_rater', 'sigma2_error',
        'ICC(2,1)', 'ICC(2,3)', 'ICC(2,4)', 'Delta ICC(2,1)', 'Full ICC(2,1)', 'Delta Full ICC(2,1)',
    ]].to_string(index=False, float_format=lambda x: f'{x:.4f}'))

    df_lmm_loo_after = None
    if flagged_experts:
        df_after = df_work[~df_work['expert id'].isin(flagged_experts)]
        base_after = _lmm_subset_row(df_after, f'Excl. {flagged_experts}')
        after_rows = [base_after] + [
            _lmm_subset_row(
                df_after[df_after['expert id'].ne(eid)],
                f'Excl. {sorted(flagged_experts + [int(eid)])}',
            )
            for eid in sorted(df_after['expert id'].unique())
        ]
        df_lmm_loo_after = pd.DataFrame(after_rows)
        df_lmm_loo_after['Delta ICC(2,1)'] = df_lmm_loo_after['ICC(2,1)'] - base_after['ICC(2,1)']
        df_lmm_loo_after = df_lmm_loo_after.sort_values('ICC(2,1)', ascending=False).reset_index(drop=True)
        print(f'\nLeave-One-More-Out REML LMM ICC(2,k) Sensitivity after removing {flagged_experts} (Task 2 + Global %):')
        print(df_lmm_loo_after[[
            'Excluded', 'N ratings', 'min_k', 'sigma2_speaker', 'sigma2_rater', 'sigma2_error',
            'ICC(2,1)', 'ICC(2,3)', 'ICC(2,4)', 'Delta ICC(2,1)', 'alpha_ord T2+G',
        ]].to_string(index=False, float_format=lambda x: f'{x:.4f}'))

    df_outlier_summary.attrs['lmm_loo'] = df_lmm_loo
    df_outlier_summary.attrs['lmm_loo_after_flagged'] = df_lmm_loo_after

    # 2-panel diagnostic figure
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(16, 6.2), gridspec_kw={'width_ratios': [1.0, 1.35]})
    plot_df = df_outlier_summary.sort_values('MAD T2+G (/14)', ascending=True).reset_index(drop=True)
    y_pos = np.arange(len(plot_df))
    bar_colors = ['#D55E00' if flag else '#4C72B0' for flag in plot_df['Outlier flag']]
    ax1.barh(y_pos, plot_df['MAD T2+G (/14)'], color=bar_colors, alpha=0.88)
    for idx, row in plot_df.iterrows():
        ax1.text(
            row['MAD T2+G (/14)'] + 0.04, idx,
            f"Bias={row['Bias T2+G (/14)']:+.2f}, Δα={row['Delta alpha_ord T2+G']:+.3f} (n={int(row['N recordings'])})",
            va='center', ha='left', fontsize=8.0
        )
    ax1.set_yticks(y_pos, [f"Expert {int(eid)}" for eid in plot_df['Expert ID']])
    ax1.set_xlim(0, max(plot_df['MAD T2+G (/14)'].max() * 1.95, 2.0))
    ax1.set_xlabel('Mean absolute deviation from same-recording peers (Task 2 + Global / 14)')
    ax1.set_title('Expert rater deviation & leave-one-out alpha impact')

    ordered_eids = plot_df['Expert ID'].iloc[::-1].tolist()
    heat_norm = (
        df_criterion_deviations
        .pivot(index='Expert ID', columns='Criterion', values='Norm peer diff (/max)')
        .reindex(index=ordered_eids, columns=EXPERT_CRITERIA)
        .to_numpy(dtype=float)
    )
    heat_sole = (
        df_criterion_deviations
        .pivot(index='Expert ID', columns='Criterion', values='Sole dissent count')
        .reindex(index=ordered_eids, columns=EXPERT_CRITERIA)
        .to_numpy(dtype=float)
    )
    cmap = plt.get_cmap('RdBu_r').copy()
    im = ax2.imshow(heat_norm, vmin=-0.6, vmax=0.6, cmap=cmap, aspect='auto')
    ax2.set_yticks(range(len(ordered_eids)), [f'Expert {int(e)}' for e in ordered_eids], fontsize=8.5)
    ax2.set_xticks(range(len(EXPERT_CRITERIA)), EXPERT_CRITERIA, rotation=45, ha='right', fontsize=8)
    for r_idx in range(len(ordered_eids)):
        for c_idx in range(len(EXPERT_CRITERIA)):
            sole = heat_sole[r_idx, c_idx]
            if np.isfinite(sole) and sole > 0:
                val = heat_norm[r_idx, c_idx]
                txt_col = 'white' if abs(val) > 0.35 else 'black'
                ax2.text(c_idx, r_idx, f'{int(sole)}', ha='center', va='center', fontsize=8, fontweight='bold', color=txt_col)
    fig.colorbar(im, ax=ax2, label='Mean signed peer diff (/ criterion max)')
    ax2.set_title('Criterion-level signed peer deviation (numbers = sole-dissenter counts)')

    fig.suptitle('Expert Panel Outlier Detection (Leave-One-Out Peer Comparison)', y=1.01)
    fig.tight_layout()
    _save_figure(fig, output_dir / 'fig_expert_outlier_detection.pdf', dpi=150, bbox_inches='tight')
    plt.close(fig)
    return df_outlier_summary, df_criterion_deviations, flagged_experts


def _safe_criterion_icc(sub_df, criterion):
    """Fit REML LMM ICC(2,1) and ICC(2,5) for a single rubric criterion; return (nan, nan) if degenerate."""
    if sub_df[criterion].nunique() < 2:
        return np.nan, np.nan
    lmm_df = sub_df[['Recording_Key', 'expert id', criterion]].rename(
        columns={'Recording_Key': 'recording_id', 'expert id': 'rater_id', criterion: 'score'}
    )
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')
            comp = _fit_lmm_variance_components(lmm_df, criterion)
        sp, ra, er = comp['sigma2_speaker'], comp['sigma2_rater'], comp['sigma2_error']
        denom1 = sp + ra + er
        denom5 = sp + (ra + er) / 5.0
        icc21 = sp / denom1 if denom1 > 0 else np.nan
        icc25 = sp / denom5 if denom5 > 0 else np.nan
        return float(icc21), float(icc25)
    except Exception:
        return np.nan, np.nan


def expert_criterion_loo_analysis(df_expert_ratings, output_dir=Path('outputs')):
    """Compute 14-criterion leave-one-expert-out sensitivity for alpha_ord and REML LMM ICC(2,1)."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    expert_ids = sorted(int(e) for e in df_expert_ratings['expert id'].unique())

    summary_rows = []
    alpha_delta_mat = pd.DataFrame(index=EXPERT_CRITERIA, columns=expert_ids, dtype=float)
    icc_delta_mat = pd.DataFrame(index=EXPERT_CRITERIA, columns=expert_ids, dtype=float)
    exact_mat = pd.DataFrame(index=EXPERT_CRITERIA, columns=expert_ids, dtype=float)

    for criterion in EXPERT_CRITERIA:
        mat_base = df_expert_ratings.pivot_table(
            index='Recording_Key', columns='expert id', values=criterion
        ).to_numpy(dtype=float)
        base_alpha = krippendorff_alpha_ordinal(mat_base)
        base_exact = pairwise_exact_agreement(mat_base)
        base_icc21, base_icc25 = _safe_criterion_icc(df_expert_ratings, criterion)

        d_alphas = {}
        d_iccs = {}
        exacts = {}
        for eid in expert_ids:
            sub = df_expert_ratings[df_expert_ratings['expert id'].ne(eid)]
            mat_sub = sub.pivot_table(
                index='Recording_Key', columns='expert id', values=criterion
            ).to_numpy(dtype=float)
            a_loo = krippendorff_alpha_ordinal(mat_sub)
            e_loo = pairwise_exact_agreement(mat_sub)
            icc_loo, _ = _safe_criterion_icc(sub, criterion)

            da = float(a_loo - base_alpha) if (np.isfinite(a_loo) and np.isfinite(base_alpha)) else np.nan
            di = float(icc_loo - base_icc21) if (np.isfinite(icc_loo) and np.isfinite(base_icc21)) else np.nan
            d_alphas[eid] = da
            d_iccs[eid] = di
            exacts[eid] = float(e_loo) if np.isfinite(e_loo) else np.nan
            alpha_delta_mat.loc[criterion, eid] = da
            icc_delta_mat.loc[criterion, eid] = di
            exact_mat.loc[criterion, eid] = exacts[eid]

        finite_da = [(eid, val) for eid, val in d_alphas.items() if np.isfinite(val)]
        finite_di = [(eid, val) for eid, val in d_iccs.items() if np.isfinite(val)]
        if finite_da:
            finite_da_sorted = sorted(finite_da, key=lambda kv: kv[1], reverse=True)
            top_a_eid, max_d_alpha = finite_da_sorted[0]
            second_d_alpha = finite_da_sorted[1][1] if len(finite_da_sorted) > 1 else np.nan
        else:
            top_a_eid, max_d_alpha, second_d_alpha = None, np.nan, np.nan

        if finite_di:
            finite_di_sorted = sorted(finite_di, key=lambda kv: kv[1], reverse=True)
            top_i_eid, max_d_icc = finite_di_sorted[0]
            second_d_icc = finite_di_sorted[1][1] if len(finite_di_sorted) > 1 else np.nan
        else:
            top_i_eid, max_d_icc, second_d_icc = None, np.nan, np.nan

        # Check if any LOO panel collapses variance to 100% unanimous agreement (e.g. Global: Cohesion excl E1)
        collapsed_eids = [
            eid for eid in expert_ids
            if not np.isfinite(d_alphas[eid]) and np.isfinite(exacts[eid]) and exacts[eid] >= 0.9999
        ]
        max_alpha_after = (base_alpha + max_d_alpha) if (np.isfinite(base_alpha) and np.isfinite(max_d_alpha)) else np.nan

        if np.isfinite(base_exact) and base_exact >= 0.9999:
            pattern = 'Ceiling / 100% agree (base)'
        elif collapsed_eids:
            pattern = f'Single-rater artifact (E{collapsed_eids[0]} -> 100% agree)'
        elif (
            np.isfinite(max_alpha_after) and max_alpha_after >= 0.60
            and np.isfinite(max_d_alpha) and np.isfinite(second_d_alpha)
            and max_d_alpha >= 0.08 and (max_d_alpha - second_d_alpha) >= 0.05
        ):
            pattern = 'Single-rater artifact'
        elif (
            np.isfinite(max_d_alpha) and max_d_alpha >= 0.10
            and np.isfinite(max_alpha_after) and max_alpha_after < 0.50
        ):
            pattern = 'Low baseline (multi-rater; top gain still <0.50)'
        elif not np.isfinite(base_alpha) or base_alpha >= 0.70:
            pattern = 'High baseline / ceiling'
        else:
            pattern = 'Diffuse disagreement'

        summary_rows.append({
            'Criterion': criterion,
            'Scale': f'0–{EXPERT_CRITERION_MAX[criterion]}',
            'Baseline alpha_ord': base_alpha,
            'Baseline ICC(2,1)': base_icc21,
            'Baseline exact': base_exact,
            'Exact (excl E1)': exacts.get(1, np.nan),
            'Delta alpha (excl E1)': d_alphas.get(1, np.nan),
            'Delta alpha (excl E4)': d_alphas.get(4, np.nan),
            'Max LOO Delta alpha': max_d_alpha,
            'Top-gain Expert (alpha)': f'E{top_a_eid}' if top_a_eid is not None else 'NaN',
            'Delta ICC(2,1) (excl E1)': d_iccs.get(1, np.nan),
            'Delta ICC(2,1) (excl E4)': d_iccs.get(4, np.nan),
            'Max LOO Delta ICC(2,1)': max_d_icc,
            'Top-gain Expert (ICC)': f'E{top_i_eid}' if top_i_eid is not None else 'NaN',
            'Pattern': pattern,
        })

    df_crit_loo_summary = pd.DataFrame(summary_rows)
    df_crit_loo_summary.attrs['alpha_delta_matrix'] = alpha_delta_mat
    df_crit_loo_summary.attrs['icc_delta_matrix'] = icc_delta_mat
    df_crit_loo_summary.attrs['exact_agreement_matrix'] = exact_mat

    print('\nLeave-One-Expert-Out Sensitivity Across All 14 Analytic Criteria (Ordinal alpha & REML LMM ICC(2,1)):')
    display_cols = [
        'Criterion', 'Scale', 'Baseline alpha_ord', 'Baseline ICC(2,1)', 'Exact (excl E1)',
        'Delta alpha (excl E1)', 'Delta alpha (excl E4)', 'Max LOO Delta alpha', 'Top-gain Expert (alpha)',
        'Delta ICC(2,1) (excl E1)', 'Delta ICC(2,1) (excl E4)', 'Max LOO Delta ICC(2,1)', 'Top-gain Expert (ICC)',
        'Pattern',
    ]
    print(df_crit_loo_summary[display_cols].to_string(index=False, float_format=lambda x: f'{x:.3f}'))

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(16.5, 6.8), sharey=True)
    x_labels = [f'E{eid}' for eid in expert_ids]
    cmap = plt.get_cmap('RdBu_r').copy()
    cmap.set_bad('#EAEAEA')

    for ax, mat_df, title in [
        (ax1, alpha_delta_mat, 'LOO Δ Krippendorff α_ord (gray = 0 variance)'),
        (ax2, icc_delta_mat, 'LOO Δ REML LMM ICC(2,1) (gray = degenerate/0 var)'),
    ]:
        arr = mat_df.to_numpy(dtype=float)
        im = ax.imshow(arr, vmin=-0.20, vmax=0.20, cmap=cmap, aspect='auto')
        ax.set_xticks(range(len(expert_ids)), x_labels, fontsize=9)
        ax.set_xlabel('Excluded expert')
        ax.set_title(title, fontsize=11)
        for r_idx, crit in enumerate(EXPERT_CRITERIA):
            for c_idx, eid in enumerate(expert_ids):
                val = arr[r_idx, c_idx]
                if np.isfinite(val):
                    txt_col = 'white' if abs(val) > 0.12 else 'black'
                    ax.text(c_idx, r_idx, f'{val:+.2f}'.replace('+0.00', '0.00').replace('-0.00', '0.00'),
                            ha='center', va='center', fontsize=7.2, color=txt_col)
                else:
                    ex_v = exact_mat.loc[crit, eid]
                    lbl = '100%' if (np.isfinite(ex_v) and ex_v >= 0.9999) else 'NaN'
                    ax.text(c_idx, r_idx, lbl, ha='center', va='center', fontsize=7.0, fontweight='bold', color='#444444')
        fig.colorbar(im, ax=ax, shrink=0.88, pad=0.02)

    ax1.set_yticks(range(len(EXPERT_CRITERIA)), EXPERT_CRITERIA, fontsize=9)
    fig.suptitle(
        '14-Criterion Leave-One-Expert-Out Sensitivity: Isolated Artifact (Cohesion) vs. Diffuse Disagreement (Pronunciation)',
        y=1.01, fontsize=12
    )
    fig.tight_layout()
    _save_figure(fig, output_dir / 'fig_expert_criterion_loo.pdf', dpi=150, bbox_inches='tight')
    plt.close(fig)
    return df_crit_loo_summary, alpha_delta_mat, icc_delta_mat


DEFAULT_EXTENDED_CONNECTORS = {
    'a', 'ale', 'protože', 'jako', 'pak', 'například',
    'nebo', 'i', 'ani', 'když', 'že', 'aby', 'kdyby', 'potom', 'tak', 'takže',
    'proto', 'taky', 'také', 'třeba', 'navíc', 'přesto', 'jinak', 'tedy',
    'totiž', 'vlastně', 'hlavně', 'nejdřív', 'nakonec', 'přitom', 'ovšem',
    'sice', 'dokonce', 'zároveň', 'však', 'jenže', 'než', 'zatímco',
    'jestli', 'pokud', 'avšak', 'nicméně', 'tudíž', 'dále', 'mezitím',
}
RUBRIC_CORE_CONNECTORS = {'a', 'ale', 'protože', 'jako', 'pak', 'například'}
UDPIPE_BIN = Path('/net/projects/udpipe/bin/udpipe-latest')
UDPIPE_MODEL = Path('/net/projects/udpipe/models/udpipe-ud-2.5-191206/czech-pdt-ud-2.5-191206.udpipe')


def load_czedlex_lexicon(tsv_candidates=None, custom_connectors=None):
    """Load the CzeDLex 1.1 Dev word lexicon (punctuation and #neg excluded) into matching structures."""
    tsv_candidates = tsv_candidates or [
        Path('czedlex_1_1_words.tsv'),
        Path('for_paper/2026/czedlex_1_1_words.tsv'),
        Path(__file__).resolve().parent / 'czedlex_1_1_words.tsv',
    ]
    tsv_path = next((Path(p) for p in tsv_candidates if Path(p).exists()), None)
    if tsv_path is None:
        raise FileNotFoundError('Could not find czedlex_1_1_words.tsv')

    df_lex = pd.read_csv(tsv_path, sep='\t', dtype=str).fillna('')
    if custom_connectors is not None:
        if isinstance(custom_connectors, (str, Path)) and Path(custom_connectors).exists():
            extras = [
                line.strip().lower()
                for line in Path(custom_connectors).read_text(encoding='utf-8').splitlines()
                if line.strip() and not line.strip().startswith('#')
            ]
        elif not isinstance(custom_connectors, (str, Path)):
            extras = [str(x).strip().lower() for x in custom_connectors if str(x).strip()]
        else:
            extras = []
        existing = set(df_lex['entry'].str.lower())
        extra_rows = [
            {'entry': e, 'category': 'primary', 'structure': 'multi' if ' ' in e else 'single', 'en_gloss': 'custom'}
            for e in extras if any(ch.isalpha() for ch in e) and e not in existing
        ]
        if extra_rows:
            df_lex = pd.concat([df_lex, pd.DataFrame(extra_rows)], ignore_index=True)

    def _build_index(sub_df):
        multi = []
        correlative = []
        single = {}
        for row in sub_df.itertuples(index=False):
            entry = row.entry.strip().lower()
            if row.structure == 'multi':
                parts = tuple(t.strip('.,;:!?') for t in re.split(r'\s+', entry) if t.strip('.,;:!?'))
                if parts:
                    multi.append((entry, parts))
            elif row.structure == 'correlative':
                halves = [h.strip() for h in entry.split('~')]
                if len(halves) == 2:
                    correlative.append((entry, halves[0].rstrip('.'), halves[1].rstrip('.')))
            else:
                norm = entry.rstrip('.')
                single[entry] = entry
                single[norm] = entry
        multi.sort(key=lambda item: len(item[1]), reverse=True)
        return {'multi': multi, 'correlative': correlative, 'single': single}

    primary_df = df_lex[df_lex['category'].eq('primary')]
    return {
        'df': df_lex,
        'path': tsv_path,
        'primary': _build_index(primary_df),
        'all': _build_index(df_lex),
        'secondary_entries': set(df_lex.loc[df_lex['category'].eq('secondary'), 'entry'].str.lower()),
    }


def _match_czedlex_utterance(utt_tokens, index_dict):
    """Extract canonical CzeDLex matches (multi -> correlative -> single) on one utterance's non-punct tokens."""
    n = len(utt_tokens)
    consumed = [False] * n
    matched = []

    def _tok_matches(tok_tuple, target):
        surf, lem, _ = tok_tuple
        return surf == target or lem == target or surf.rstrip('.') == target or lem.rstrip('.') == target

    # 1. Multi-word contiguous expressions (longest first)
    for canonical, parts in index_dict['multi']:
        m_len = len(parts)
        if n < m_len:
            continue
        i = 0
        while i <= n - m_len:
            if not any(consumed[i:i + m_len]) and all(
                _tok_matches(utt_tokens[i + j], parts[j]) for j in range(m_len)
            ):
                for j in range(m_len):
                    consumed[i + j] = True
                matched.append(canonical)
                i += m_len
            else:
                i += 1

    # 2. Correlative pairs (e.g. 'buď ~ nebo') within utterance
    for canonical, left_tok, right_tok in index_dict['correlative']:
        idx = 0
        while idx < n:
            if consumed[idx] or not _tok_matches(utt_tokens[idx], left_tok):
                idx += 1
                continue
            partner = next(
                (j for j in range(idx + 1, n) if not consumed[j] and _tok_matches(utt_tokens[j], right_tok)),
                None,
            )
            if partner is not None:
                consumed[idx] = True
                consumed[partner] = True
                matched.append(canonical)
                idx = partner + 1
            else:
                idx += 1

    # 3. Single-word entries (lemma-first; block PROPN false positives & DET 'to' -> 'ten')
    single_map = index_dict['single']
    for idx, (surf, lem, upos) in enumerate(utt_tokens):
        if consumed[idx] or upos == 'PROPN':
            continue
        keys = (lem, lem.rstrip('.'))
        if upos in {'CCONJ', 'SCONJ'}:
            keys = keys + (surf, surf.rstrip('.'))
        cand_key = next((k for k in keys if k in single_map), None)
        if cand_key is not None:
            matched.append(single_map[cand_key])
    return matched


def _entropy_stats(counter):
    """Return (unique_types, Shannon entropy H in bits, perplexity 2^H, Pielou evenness, 'a' share %)."""
    total = sum(counter.values())
    if total == 0:
        return 0, 0.0, 1.0, 0.0, 0.0
    probs = np.array([cnt / total for cnt in counter.values()], dtype=float)
    entropy = float(-np.sum(probs * np.log2(probs)))
    perplexity = float(2.0 ** entropy)
    k = len(counter)
    evenness = float(entropy / np.log2(k)) if k > 1 else 0.0
    a_share = float(100.0 * counter.get('a', 0) / total)
    return k, entropy, perplexity, evenness, a_share


def _compute_token_metrics(utterances_tokens, lex_bundle):
    """Compute CzeDLex Primary, CzeDLex All, Rubric Core, and UD conjunction metrics on a token stream."""
    from collections import Counter

    cand_words = 0
    core_cnt = 0
    ud_conj_cnt = 0
    prim_counter = Counter()
    all_counter = Counter()
    sec_counter = Counter()
    secondary_set = lex_bundle['secondary_entries']

    for utt in utterances_tokens:
        for _, lem, upos in utt:
            cand_words += 1
            if lem in RUBRIC_CORE_CONNECTORS:
                core_cnt += 1
            if upos in {'CCONJ', 'SCONJ'}:
                ud_conj_cnt += 1
        prim_matches = _match_czedlex_utterance(utt, lex_bundle['primary'])
        all_matches = _match_czedlex_utterance(utt, lex_bundle['all'])
        prim_counter.update(prim_matches)
        all_counter.update(all_matches)
        for item in all_matches:
            if item in secondary_set:
                sec_counter[item] += 1

    prim_cnt = sum(prim_counter.values())
    all_cnt = sum(all_counter.values())
    p_uniq, p_ent, p_perp, p_even, p_a_share = _entropy_stats(prim_counter)
    a_uniq, a_ent, a_perp, _, _ = _entropy_stats(all_counter)
    denom = cand_words if cand_words > 0 else np.nan
    return {
        'Cand_words': cand_words,
        'Prim_cnt': prim_cnt,
        'Prim_per_100w': 100.0 * prim_cnt / denom,
        'Prim_unique': p_uniq,
        'Prim_entropy': p_ent,
        'Prim_perplexity': p_perp,
        'Prim_evenness': p_even,
        'A_share_pct': p_a_share,
        'All_cnt': all_cnt,
        'All_per_100w': 100.0 * all_cnt / denom,
        'All_unique': a_uniq,
        'All_entropy': a_ent,
        'All_perplexity': a_perp,
        'Core_cnt': core_cnt,
        'Core_per_100w': 100.0 * core_cnt / denom,
        'UD_conj_cnt': ud_conj_cnt,
        'UD_per_100w': 100.0 * ud_conj_cnt / denom,
        'Prim_counter': prim_counter,
        'All_counter': all_counter,
        'Sec_counter': sec_counter,
    }


def _parse_teitok_utterances(xml_path):
    """Extract per-utterance [(surface_lower, lemma_lower, upos)] for candidate speech from TEITOK XML."""
    import xml.etree.ElementTree as ET

    root = ET.parse(xml_path).getroot()
    utts = []
    for u in root.findall('.//u'):
        if not u.attrib.get('who', '').startswith('CAND'):
            continue
        toks = []
        for tok in u.findall('.//tok'):
            upos = tok.attrib.get('upos', '')
            surface = (tok.text or '').strip()
            lemma = (tok.attrib.get('lemma') or surface).strip().lower()
            if upos == 'PUNCT' or not surface or not any(ch.isalpha() for ch in surface):
                continue
            toks.append((surface.lower(), lemma, upos))
        if toks:
            utts.append(toks)
    return utts


def _load_manual_a2_utterances(output_dir):
    """Load and UDPipe-tag candidate utterances from A2 manual.before_review transcripts (with disk cache)."""
    import json
    import subprocess

    manual_dirs = [
        Path('/lnet/work/projects/evaldio/tmp/data_preparation/UJOP/CCE-A2_2024_01_26/01.auto_transcript/manual.before_review'),
        Path('/lnet/work/projects/evaldio/tmp/data_preparation/UJOP/CCE-A2_2024_04_24/01.auto_transcript/manual.before_review'),
    ]
    txt_files = []
    for d in manual_dirs:
        if d.exists():
            txt_files.extend(sorted(d.glob('*.simple.txt')))
    if not txt_files:
        return []

    cache_candidates = [
        Path(output_dir) / 'udpipe_a2_manual_cache.json',
        Path('outputs/udpipe_a2_manual_cache.json'),
        Path('for_paper/2026/outputs/udpipe_a2_manual_cache.json'),
    ]
    cache_write_path = Path(output_dir) / 'udpipe_a2_manual_cache.json'
    cache = {}
    for cp in cache_candidates:
        if cp.exists():
            try:
                cache = json.loads(cp.read_text(encoding='utf-8'))
                break
            except Exception:
                cache = {}

    records = []
    to_parse_texts = []
    to_parse_meta = []  # (rec_idx, cache_key)
    for fpath in txt_files:
        m = re.match(r'^(A2ML_\d{6}_\d{2})(?:_(01|02))?-([A-Z]{2})-.*\.simple\.txt$', fpath.name)
        if not m:
            continue
        rec_key = recording_key(m.group(1))
        part = f'part{m.group(2)}' if m.group(2) else 'full'
        annotator = m.group(3)
        st = fpath.stat()
        cache_key = f'{fpath.name}:{int(st.st_mtime)}:{st.st_size}'

        rec_entry = {
            'Recording_Key': rec_key,
            'Part': part,
            'Annotator': annotator,
            'File': fpath.name,
            'Utterances': None,
        }
        rec_idx = len(records)
        records.append(rec_entry)

        if cache_key in cache:
            rec_entry['Utterances'] = [[tuple(tok) for tok in utt] for utt in cache[cache_key]]
            continue

        utt_texts = []
        for line in fpath.read_text(encoding='utf-8', errors='replace').splitlines():
            if not line.startswith('CAND'):
                continue
            _, body = line.split(':', 1)
            body = re.sub(r'\*+', ' ', body)
            body = re.sub(r'\s+', ' ', body).strip()
            if body and any(ch.isalpha() for ch in body):
                utt_texts.append(body)

        if not utt_texts:
            rec_entry['Utterances'] = []
            cache[cache_key] = []
        else:
            to_parse_meta.append((rec_idx, cache_key, len(utt_texts)))
            to_parse_texts.extend(utt_texts)

    if to_parse_texts:
        if not UDPIPE_BIN.exists() or not UDPIPE_MODEL.exists():
            raise FileNotFoundError(f'UDPipe binary or model missing: {UDPIPE_BIN}, {UDPIPE_MODEL}')
        payload = '\n\n'.join(to_parse_texts) + '\n'
        proc = subprocess.run(
            [str(UDPIPE_BIN), '--tokenize', '--tag', str(UDPIPE_MODEL)],
            input=payload,
            text=True,
            encoding='utf-8',
            capture_output=True,
            check=True,
        )
        # Split CoNLL-U output by '# newpar' paragraphs (1 paragraph == 1 utterance)
        parsed_utts = []
        cur_toks = None
        for line in proc.stdout.splitlines():
            if line.startswith('# newpar'):
                if cur_toks is not None:
                    parsed_utts.append(cur_toks)
                cur_toks = []
            elif line and not line.startswith('#'):
                cols = line.split('\t')
                if len(cols) >= 4 and '-' not in cols[0] and '.' not in cols[0]:
                    surface = cols[1].strip()
                    lemma = cols[2].strip().lower()
                    upos = cols[3].strip()
                    if upos != 'PUNCT' and any(ch.isalpha() for ch in surface):
                        cur_toks.append((surface.lower(), lemma, upos))
        if cur_toks is not None:
            parsed_utts.append(cur_toks)

        if len(parsed_utts) != len(to_parse_texts):
            raise RuntimeError(
                f'UDPipe paragraph count mismatch: sent {len(to_parse_texts)}, got {len(parsed_utts)}'
            )
        offset = 0
        for rec_idx, cache_key, count in to_parse_meta:
            utts_slice = parsed_utts[offset:offset + count]
            offset += count
            records[rec_idx]['Utterances'] = utts_slice
            cache[cache_key] = utts_slice

        cache_write_path.parent.mkdir(parents=True, exist_ok=True)
        cache_write_path.write_text(json.dumps(cache, ensure_ascii=False), encoding='utf-8')

    return records


def _load_a2_etalon_scores():
    """Load official ÚJOP A2 etalon percentages and pass/fail results by Recording_Key."""
    import json

    scores = {}
    for d in sorted(Path('/lnet/work/projects/evaldio/tmp/data_preparation/UJOP').glob('CCE-A2_*/20.extract_labels')):
        for jf in sorted(d.glob('*.json')):
            txt = jf.read_text(encoding='utf-8').replace('NaN', 'null')
            obj = json.loads(txt)
            rk = recording_key(obj.get('exam_id', jf.name))
            avg = obj.get('avg', {})
            if rk and avg.get('etalon_perc') is not None:
                scores[rk] = {
                    'Official_Score_Pct': float(avg['etalon_perc']) * 100.0,
                    'Pass': avg.get('result'),
                }
    return scores


def _aggregate_recording_units(units_by_rec, lex_bundle):
    """Aggregate metric dicts per recording, handling multi-annotator pairs without double counting."""
    from collections import Counter

    rows = []
    metric_keys = [
        'Cand_words', 'Prim_cnt', 'Prim_per_100w', 'Prim_unique', 'Prim_entropy',
        'Prim_perplexity', 'Prim_evenness', 'A_share_pct',
        'All_cnt', 'All_per_100w', 'All_unique', 'All_entropy', 'All_perplexity',
        'Core_cnt', 'Core_per_100w', 'UD_conj_cnt', 'UD_per_100w',
    ]
    for rk, unit_metrics in sorted(units_by_rec.items()):
        if not unit_metrics:
            continue
        prim_all = Counter()
        sec_all = Counter()
        for um in unit_metrics:
            prim_all.update(um['Prim_counter'])
            sec_all.update(um['Sec_counter'])
        top_str = ', '.join(f'{w}({c})' for w, c in prim_all.most_common(5))
        sec_str = ', '.join(f'{w}({c})' for w, c in sec_all.most_common(4))
        row = {
            'Recording_Key': rk,
            'N annot': int(unit_metrics[0].get('n_annot', len(unit_metrics))),
            'Has T1': bool(unit_metrics[0].get('has_t1', False)),
            'Has T23': bool(unit_metrics[0].get('has_t23', False)),
            'Top connectors': top_str,
            'Top secondary': sec_str,
        }
        for mk in metric_keys:
            row[mk] = float(np.mean([um[mk] for um in unit_metrics]))
        rows.append(row)
    return pd.DataFrame(rows)


def cohesion_connector_analysis(
    df_expert_ratings, df_student_ratings=None, label_map=None,
    transcript_dir=None, custom_connectors=None, output_dir=Path('outputs')
):
    """Quantify CzeDLex connector density, entropy/perplexity, and discourse clusters across Task 2 and All Tasks."""
    from collections import Counter
    from sklearn.cluster import KMeans
    from sklearn.metrics import silhouette_score
    from sklearn.preprocessing import StandardScaler

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    lex_bundle = load_czedlex_lexicon(custom_connectors=custom_connectors)

    candidate_dirs = [Path(transcript_dir)] if transcript_dir else [
        Path('/lnet/work/projects/evaldio/tmp/data_preparation/70.releasing/pool/release_A2_202410'),
    ]
    resolved_dir = next((p for p in candidate_dirs if p.exists()), None)
    if resolved_dir is None:
        print('Transcript directory for cohesion connector analysis was not found; skipping.')
        return None, None

    parsed_files = sorted(resolved_dir.glob('*.xml.parsed'))
    if not parsed_files:
        print(f'No *.xml.parsed files found in {resolved_dir}; skipping cohesion analysis.')
        return None, None

    # 1. Load gold UDPipe-parsed release_A2_202410 XMLs (Tasks 2 & 3)
    rel_utts = {}  # (Recording_Key, Annotator, Exercise) -> list of utterances
    for fpath in parsed_files:
        rec_key = recording_key(fpath.name)
        if not rec_key:
            continue
        m = re.match(r'^([A-Za-z0-9_]+)-([A-Z]{2})-from_.*-(exer\d+)\.xml\.parsed$', fpath.name)
        annotator = m.group(2) if m else 'UNK'
        exercise = m.group(3) if m else 'exer'
        utts = _parse_teitok_utterances(fpath)
        rel_utts.setdefault((rec_key, annotator), {})[exercise] = utts

    # 2. Load & UDPipe-parse manual.before_review transcripts (includes Task 1 + full A2 corpus)
    manual_records = _load_manual_a2_utterances(output_dir)
    etalon_scores = _load_a2_etalon_scores()

    study_keys = set(df_expert_ratings['Recording_Key'].dropna())

    # Organize manual utterances by Recording_Key -> part -> list of (Annotator, utts)
    man_by_rec = {}
    for rec in manual_records:
        man_by_rec.setdefault(rec['Recording_Key'], {}).setdefault(rec['Part'], []).append(
            (rec['Annotator'], rec['Utterances'])
        )

    # 3. Study 18 All Tasks (Task 1 from manual_before_review part01 + Tasks 2+3 from release_A2_202410)
    study_all_units = {}
    for rk in sorted(study_keys):
        t1_list = man_by_rec.get(rk, {}).get('part01', [])
        rel_anns = {ann: ex_map for (r, ann), ex_map in rel_utts.items() if r == rk}
        if not rel_anns:
            continue
        t1_sources = t1_list if t1_list else [(None, [])]
        units = []
        for _, t1_utts in t1_sources:
            for ann, ex_map in sorted(rel_anns.items()):
                comb_utts = list(t1_utts) + list(ex_map.get('exer2', [])) + list(ex_map.get('exer3', []))
                met = _compute_token_metrics(comb_utts, lex_bundle)
                met['has_t1'] = bool(t1_utts)
                met['has_t23'] = True
                met['n_annot'] = max(len(rel_anns), len(t1_list))
                units.append(met)
        study_all_units[rk] = units

    # 4. Study 18 & Corpus-wide Task 2 only (exer2 in release_A2_202410)
    corpus_t2_units = {}
    for (rk, ann), ex_map in sorted(rel_utts.items()):
        if 'exer2' not in ex_map:
            continue
        met = _compute_token_metrics(ex_map['exer2'], lex_bundle)
        met['has_t1'] = False
        met['has_t23'] = False
        met['n_annot'] = 1
        corpus_t2_units.setdefault(rk, []).append(met)
    for rk, units in corpus_t2_units.items():
        for u in units:
            u['n_annot'] = len(units)

    df_study_all = _aggregate_recording_units(study_all_units, lex_bundle)
    df_corpus_t2 = _aggregate_recording_units(corpus_t2_units, lex_bundle)
    for rk_df in (df_corpus_t2,):
        rk_df['Official_Score_Pct'] = rk_df['Recording_Key'].map(lambda k: etalon_scores.get(k, {}).get('Official_Score_Pct', np.nan))
        rk_df['Pass'] = rk_df['Recording_Key'].map(lambda k: etalon_scores.get(k, {}).get('Pass', None))
        rk_df['In_Study18'] = rk_df['Recording_Key'].isin(study_keys)
        rk_df['Recording'] = rk_df['Recording_Key'].map(
            lambda k: format_recording_label(k, label_map) if k in study_keys else k
        )

    # 5. Full A2 Corpus All Tasks (manual.before_review across both batches, N ~ 73)
    corpus_all_units = {}
    for rk, parts in sorted(man_by_rec.items()):
        p1_list = parts.get('part01', [])
        p2_list = parts.get('part02', [])
        full_list = parts.get('full', [])
        units = []
        if full_list:
            for _, utts in full_list:
                met = _compute_token_metrics(utts, lex_bundle)
                met['has_t1'] = True
                met['has_t23'] = True
                met['n_annot'] = len(full_list)
                units.append(met)
        elif p1_list and p2_list:
            n_eff = max(len(p1_list), len(p2_list))
            for _, u1 in p1_list:
                for _, u2 in p2_list:
                    met = _compute_token_metrics(list(u1) + list(u2), lex_bundle)
                    met['has_t1'] = True
                    met['has_t23'] = True
                    met['n_annot'] = n_eff
                    units.append(met)
        elif p1_list or p2_list:
            src = p1_list if p1_list else p2_list
            for _, u in src:
                met = _compute_token_metrics(u, lex_bundle)
                met['has_t1'] = bool(p1_list)
                met['has_t23'] = bool(p2_list)
                met['n_annot'] = len(src)
                units.append(met)
        if units:
            corpus_all_units[rk] = units

    df_corpus_all = _aggregate_recording_units(corpus_all_units, lex_bundle)
    df_corpus_all['Official_Score_Pct'] = df_corpus_all['Recording_Key'].map(
        lambda k: etalon_scores.get(k, {}).get('Official_Score_Pct', np.nan)
    )
    df_corpus_all['Pass'] = df_corpus_all['Recording_Key'].map(
        lambda k: etalon_scores.get(k, {}).get('Pass', None)
    )
    df_corpus_all['In_Study18'] = df_corpus_all['Recording_Key'].isin(study_keys)
    df_corpus_all['Recording'] = df_corpus_all['Recording_Key'].map(
        lambda k: format_recording_label(k, label_map) if k in study_keys else k
    )

    if df_study_all.empty:
        print('No parsed transcripts matched the 18 study recordings.')
        return None, None

    # Rename study columns cleanly and merge Task 2 only + Expert Cohesion
    rename_clean = {
        'Cand_words': 'Cand words',
        'Prim_cnt': 'Prim cnt',
        'Prim_per_100w': 'Prim / 100w',
        'Prim_unique': 'Unique types',
        'Prim_entropy': 'Entropy (bits)',
        'Prim_perplexity': 'Perplexity',
        'Prim_evenness': 'Evenness',
        'A_share_pct': "'a' share (%)",
        'All_per_100w': 'All CzeDLex / 100w',
        'Core_per_100w': 'Core / 100w',
        'UD_per_100w': 'UD conj / 100w',
    }
    df_study_all = df_study_all.rename(columns=rename_clean)
    df_t2_study = df_corpus_t2[df_corpus_t2['Recording_Key'].isin(study_keys)].rename(columns={
        'Cand_words': 'T2 Cand words',
        'Prim_per_100w': 'T2 Prim / 100w',
        'Prim_unique': 'T2 Unique types',
        'Prim_entropy': 'T2 Entropy (bits)',
        'Prim_perplexity': 'T2 Perplexity',
        'A_share_pct': "T2 'a' share (%)",
        'All_per_100w': 'T2 All CzeDLex / 100w',
        'Core_per_100w': 'T2 Core / 100w',
        'UD_per_100w': 'T2 UD conj / 100w',
    })[[
        'Recording_Key', 'T2 Cand words', 'T2 Prim / 100w', 'T2 Unique types',
        'T2 Entropy (bits)', 'T2 Perplexity', "T2 'a' share (%)",
        'T2 All CzeDLex / 100w', 'T2 Core / 100w', 'T2 UD conj / 100w',
    ]]

    cohesion_col = 'Global: Cohesion'
    exp_all = df_expert_ratings.groupby('Recording_Key')[cohesion_col].mean().rename('Cohesion mean (all)')
    exp_peers = (
        df_expert_ratings[df_expert_ratings['expert id'].ne(1)]
        .groupby('Recording_Key')[cohesion_col]
        .mean()
        .rename('Cohesion mean (excl E1)')
    )
    e1_cohesion = (
        df_expert_ratings[df_expert_ratings['expert id'].eq(1)]
        .set_index('Recording_Key')[cohesion_col]
        .rename('Expert 1 Cohesion')
    )

    df_res = (
        df_study_all.merge(df_t2_study, on='Recording_Key', how='left')
        .merge(exp_all, on='Recording_Key', how='left')
        .merge(exp_peers, on='Recording_Key', how='left')
        .merge(e1_cohesion, on='Recording_Key', how='left')
    )
    df_res['Recording'] = df_res['Recording_Key'].map(lambda k: format_recording_label(k, label_map))
    df_res = df_res.iloc[
        sorted(range(len(df_res)), key=lambda i: _label_sort_key(df_res.loc[i, 'Recording']))
    ].reset_index(drop=True)

    # Diagnostic check on Secondary vs Primary CzeDLex & 'ne' polysemy on full corpus
    sec_tot = Counter()
    prim_tot = Counter()
    for units in corpus_all_units.values():
        sec_tot.update(units[0]['Sec_counter'])
        prim_tot.update(units[0]['Prim_counter'])
    prim_total_hits = sum(prim_tot.values())
    ne_pct = 100.0 * prim_tot.get('ne', 0) / prim_total_hits if prim_total_hits else 0.0
    a_pct_glob = 100.0 * prim_tot.get('a', 0) / prim_total_hits if prim_total_hits else 0.0

    n_lex_prim = int(lex_bundle['df']['category'].eq('primary').sum())
    n_lex_sec = int(lex_bundle['df']['category'].eq('secondary').sum())
    print(
        f'Objective Cohesion Analysis using CzeDLex 1.1 Dev Word Lexicon '
        f'({n_lex_prim} primary + {n_lex_sec} secondary = {n_lex_prim + n_lex_sec} words; punct "- : ;" & #neg excluded):'
    )
    print(
        f'  - Scopes: All Tasks (Task 1 from manual.before_review + Tasks 2+3 from {resolved_dir.name}) '
        f'and T2 (Task 2 exer2 only; N = {len(df_res)} study recordings).'
    )
    print(
        f"  - Lexical transparency (Full A2 corpus): Primary hits dominated by 'a' ({a_pct_glob:.1f}%) and 'ne' ({ne_pct:.1f}%); "
        f"top Secondary hits: {', '.join(f'{w}({c})' for w, c in sec_tot.most_common(6))}."
    )

    display_cols = [
        'Recording', 'N annot', 'Cand words', 'Prim / 100w', 'Unique types',
        'Entropy (bits)', 'Perplexity', "'a' share (%)", 'All CzeDLex / 100w',
        'T2 Prim / 100w', 'T2 Perplexity',
        'Cohesion mean (all)', 'Expert 1 Cohesion', 'Top connectors',
    ]
    print('\nStudy Recordings (R1–R18): CzeDLex Primary/All Density, Shannon Entropy, Perplexity & Task 2 Comparison:')
    print(df_res[display_cols].to_string(index=False, float_format=lambda x: f'{x:.2f}'))

    dist_cols = [
        'Cand words', 'Prim / 100w', 'Unique types', 'Entropy (bits)', 'Perplexity',
        "'a' share (%)", 'All CzeDLex / 100w', 'Core / 100w', 'UD conj / 100w',
        'T2 Cand words', 'T2 Prim / 100w', 'T2 Unique types', 'T2 Entropy (bits)', 'T2 Perplexity', "T2 'a' share (%)",
    ]
    dist_rows = []
    for metric_col in dist_cols:
        s = df_res[metric_col].dropna()
        dist_rows.append({
            'Metric (All Tasks 1+2+3 unless T2)': metric_col,
            'Mean': float(s.mean()),
            'SD': float(s.std(ddof=1)),
            'Min': float(s.min()),
            'Q25': float(s.quantile(0.25)),
            'Median': float(s.median()),
            'Q75': float(s.quantile(0.75)),
            'Max': float(s.max()),
            'IQR': float(s.quantile(0.75) - s.quantile(0.25)),
        })
    df_cohesion_summary = pd.DataFrame(dist_rows)
    print('\nStudy 18 Distribution Summary Across All Tasks (1+2+3) and Task 2 Only (continuous spectrum vs. 0/1 rubric):')
    print(df_cohesion_summary.to_string(index=False, float_format=lambda x: f'{x:.2f}'))

    if df_res['Expert 1 Cohesion'].notna().any():
        e1_zero = df_res[df_res['Expert 1 Cohesion'].eq(0)]
        e1_one = df_res[df_res['Expert 1 Cohesion'].eq(1)]
        if len(e1_zero) > 0 and len(e1_one) > 0:
            print(f'\nComparison by Expert 1 Binary Cohesion Score (0 on n={len(e1_zero)} vs. 1 on n={len(e1_one)} recordings):')
            for mcol, lbl in [
                ('Prim / 100w', 'All Tasks CzeDLex Prim / 100w'),
                ('Unique types', 'All Tasks Unique types'),
                ('Perplexity', 'All Tasks Perplexity (2^H)'),
                ('T2 Prim / 100w', 'Task 2 CzeDLex Prim / 100w'),
                ('T2 Perplexity', 'Task 2 Perplexity (2^H)'),
            ]:
                u_stat, p_val = stats.mannwhitneyu(e1_zero[mcol], e1_one[mcol], alternative='two-sided')
                rho_val = float(stats.spearmanr(df_res[mcol], df_res['Cohesion mean (all)']).statistic)
                print(
                    f'  - {lbl}: median {e1_zero[mcol].median():.2f} (E1=0) vs. '
                    f'{e1_one[mcol].median():.2f} (E1=1), Mann-Whitney U={u_stat:.1f}, p={p_val:.3f}; '
                    f'Spearman rho={rho_val:.3f}'
                )

    # Correlations on Study 18 (Experts N=18) and Student R1-R8 (N=8, Task 2 only!)
    coh_corr_cols = [
        'Prim / 100w', 'Unique types', 'Perplexity', "'a' share (%)", 'All CzeDLex / 100w',
        'T2 Prim / 100w', 'T2 Unique types', 'T2 Perplexity', "T2 'a' share (%)", 'Cand words',
    ]

    def _compute_corr_table(merged_df, target_cols, metric_cols):
        corr_rows = []
        for cc in metric_cols:
            for tc in target_cols:
                if tc not in merged_df.columns:
                    continue
                valid = merged_df[[cc, tc]].dropna()
                if len(valid) < 3 or valid[cc].nunique() < 2 or valid[tc].nunique() < 2:
                    continue
                pr = stats.pearsonr(valid[cc], valid[tc])
                sr = stats.spearmanr(valid[cc], valid[tc])
                kt = stats.kendalltau(valid[cc], valid[tc], variant='b')
                corr_rows.append({
                    'Cohesion metric': cc,
                    'Target score': tc,
                    'N': int(len(valid)),
                    'Pearson r': float(pr.statistic),
                    'p(r)': float(pr.pvalue),
                    'Spearman rho': float(sr.statistic),
                    'p(rho)': float(sr.pvalue),
                    'Kendall tau-b': float(kt.statistic),
                })
        return pd.DataFrame(corr_rows)

    exp_overall_targets = ['Expert_Task2_Global_Percent', 'Expert_Full_Exam_Percent']
    exp_crit_targets = [
        'Global: Pronunciation', 'Global: Lexical range',
        'Global: Descriptive phrases', 'Global: Syntax', 'Global: Cohesion',
    ]
    exp_means_corr = df_expert_ratings.groupby('Recording_Key')[exp_overall_targets + exp_crit_targets].mean()
    df_joined = df_res.set_index('Recording_Key').join(exp_means_corr)
    df_exp_score_corrs = _compute_corr_table(df_joined, exp_overall_targets, coh_corr_cols)
    df_exp_crit_corrs = _compute_corr_table(df_joined, exp_crit_targets, coh_corr_cols)
    print(f'\nObjective Cohesion vs. Expert Overall Scores (N = {len(df_joined)} study recordings):')
    print(df_exp_score_corrs.to_string(index=False, float_format=lambda x: f'{x:.3f}'))
    print(f'\nObjective Cohesion vs. Key Expert Criteria (N = {len(df_joined)} study recordings):')
    print(df_exp_crit_corrs.to_string(index=False, float_format=lambda x: f'{x:.3f}'))

    df_stu_score_corrs = None
    if df_student_ratings is not None:
        stu_tmp = df_student_ratings.copy()
        stu_tmp['Recording_Key'] = stu_tmp['Recording'].map(recording_key)
        stu_means_corr = stu_tmp.groupby('Recording_Key')[DOMAINS].mean()
        df_stu_joined = df_res.set_index('Recording_Key').join(stu_means_corr).dropna(subset=['Overall_Proficiency'])
        df_stu_score_corrs = _compute_corr_table(
            df_stu_joined, ['Overall_Proficiency', 'Comprehensibility', 'Foreign_Accent'], coh_corr_cols
        )
        print(f'\nObjective Cohesion vs. Student Scores (N = {len(df_stu_joined)} recordings; note students heard Task 2 only):')
        print(df_stu_score_corrs.to_string(index=False, float_format=lambda x: f'{x:.3f}'))

    # 6. Full A2 Corpus (All Tasks N~73 & Task 2 N~31) + Official Exam Scores + Pass vs Fail + Clustering
    df_corpus_all = df_corpus_all.rename(columns=rename_clean)
    df_corpus_t2 = df_corpus_t2.rename(columns=rename_clean)
    df_complete_all = df_corpus_all[df_corpus_all['Has T1'] & df_corpus_all['Has T23']].copy().reset_index(drop=True)

    print(
        f'\nFull A2 Corpus Coverage: All-Tasks manual transcripts = {len(df_corpus_all)} exams '
        f'({len(df_complete_all)} complete with Task 1 + Tasks 2+3; {int(df_corpus_all["Official_Score_Pct"].notna().sum())} w/ official scores); '
        f'Task 2 only ({resolved_dir.name}) = {len(df_corpus_t2)} exams ({int(df_corpus_t2["Official_Score_Pct"].notna().sum())} w/ official scores).'
    )

    corpus_summary_rows = []
    for scope_lbl, sub_c in [
        (f'All Tasks (full N={len(df_complete_all)})', df_complete_all),
        (f'Task 2 only (N={len(df_corpus_t2)})', df_corpus_t2),
    ]:
        for mc in ['Cand words', 'Prim / 100w', 'Unique types', 'Entropy (bits)', 'Perplexity', "'a' share (%)", 'All CzeDLex / 100w']:
            s = sub_c[mc].dropna()
            corpus_summary_rows.append({
                'Scope': scope_lbl,
                'Metric': mc,
                'Mean': float(s.mean()),
                'SD': float(s.std(ddof=1)),
                'Median': float(s.median()),
                'IQR': float(s.quantile(0.75) - s.quantile(0.25)),
                'Min': float(s.min()),
                'Max': float(s.max()),
            })
    print('\nFull A2 Corpus Connector & Perplexity Distributions:')
    print(pd.DataFrame(corpus_summary_rows).to_string(index=False, float_format=lambda x: f'{x:.2f}'))

    corpus_metric_cols = ['Prim / 100w', 'Unique types', 'Entropy (bits)', 'Perplexity', "'a' share (%)", 'All CzeDLex / 100w', 'Cand words']
    df_corr_all_official = _compute_corr_table(df_complete_all, ['Official_Score_Pct'], corpus_metric_cols)
    df_corr_all_official.insert(0, 'Scope', 'All Tasks (full)')
    df_corr_t2_official = _compute_corr_table(df_corpus_t2, ['Official_Score_Pct'], corpus_metric_cols)
    df_corr_t2_official.insert(0, 'Scope', 'Task 2 only')
    df_corpus_corrs = pd.concat([df_corr_all_official, df_corr_t2_official], ignore_index=True)
    print('\nFull A2 Corpus: Objective Cohesion vs. Official ÚJOP Score (%):')
    print(df_corpus_corrs.to_string(index=False, float_format=lambda x: f'{x:.3f}'))

    # Pass vs. Fail comparison on complete All-Tasks exams
    pf_df = df_complete_all[df_complete_all['Pass'].isin([True, False])].copy()
    pf_rows = []
    if pf_df['Pass'].nunique() == 2:
        g_pass = pf_df[pf_df['Pass'].eq(True)]
        g_fail = pf_df[pf_df['Pass'].eq(False)]
        for mc in corpus_metric_cols:
            u_stat, p_val = stats.mannwhitneyu(g_pass[mc], g_fail[mc], alternative='two-sided')
            r_rb = 1.0 - (2.0 * u_stat) / (len(g_pass) * len(g_fail))
            pf_rows.append({
                'Metric': mc,
                f'Pass med (n={len(g_pass)})': float(g_pass[mc].median()),
                f'Fail med (n={len(g_fail)})': float(g_fail[mc].median()),
                f'Pass mean': float(g_pass[mc].mean()),
                f'Fail mean': float(g_fail[mc].mean()),
                'Mann-Whitney U': float(u_stat),
                'p-value': float(p_val),
                'Rank-biserial r': float(-r_rb),
            })
        df_pass_fail = pd.DataFrame(pf_rows)
        print(f'\nFull A2 Corpus (All Tasks): Pass (n={len(g_pass)}) vs. Fail (n={len(g_fail)}) Candidates:')
        print(df_pass_fail.to_string(index=False, float_format=lambda x: f'{x:.3f}'))
    else:
        df_pass_fail = pd.DataFrame()

    # Multivariate K-means clustering on complete All-Tasks corpus
    cluster_features = ['Prim / 100w', 'Unique types', 'Perplexity']
    X_raw = df_complete_all[cluster_features].to_numpy(dtype=float)
    X_std = StandardScaler().fit_transform(X_raw)
    sil_scores = {}
    models_k = {}
    for k_val in (2, 3, 4):
        if len(df_complete_all) > k_val:
            km = KMeans(n_clusters=k_val, random_state=42, n_init=20)
            labs = km.fit_predict(X_std)
            sil_scores[k_val] = float(silhouette_score(X_std, labs))
            models_k[k_val] = labs
    chosen_k = 3 if (3 in sil_scores and sil_scores[3] >= 0.25) else max(sil_scores, key=sil_scores.get)
    raw_labels = models_k[chosen_k]

    # Deterministically order clusters from lowest to highest Perplexity
    df_complete_all['Cluster_raw'] = raw_labels
    order_raw = (
        df_complete_all.groupby('Cluster_raw')['Perplexity']
        .mean().sort_values(ascending=True).index.tolist()
    )
    cluster_map = {old: idx + 1 for idx, old in enumerate(order_raw)}
    df_complete_all['Cluster'] = df_complete_all['Cluster_raw'].map(cluster_map)

    def _cluster_desc(row):
        if row['Perplexity'] <= df_complete_all['Perplexity'].quantile(0.35):
            return 'Sparse / Repetitive'
        if row['Perplexity'] >= df_complete_all['Perplexity'].quantile(0.65) and row['Unique types'] >= df_complete_all['Unique types'].median():
            return 'Rich / Diverse'
        return 'Dense / Repetitive-Moderate' if row["'a' share (%)"] > 45.0 else 'Moderate Balanced'

    prof_rows = []
    for cid, grp in df_complete_all.groupby('Cluster'):
        study_recs = sorted(
            grp.loc[grp['In_Study18'], 'Recording'].tolist(),
            key=_label_sort_key,
        )
        pf_sub = grp[grp['Pass'].isin([True, False])]
        pass_rate = 100.0 * pf_sub['Pass'].astype(float).mean() if len(pf_sub) else np.nan
        prof_rows.append({
            'Cluster': f'C{cid}',
            'N': int(len(grp)),
            'Cand words': float(grp['Cand words'].mean()),
            'Prim / 100w': float(grp['Prim / 100w'].mean()),
            'Unique types': float(grp['Unique types'].mean()),
            'Entropy (bits)': float(grp['Entropy (bits)'].mean()),
            'Perplexity': float(grp['Perplexity'].mean()),
            "'a' share (%)": float(grp["'a' share (%)"].mean()),
            'Official Score (%)': float(grp['Official_Score_Pct'].mean()),
            'Pass (%)': pass_rate,
            'Study recordings': ', '.join(study_recs) if study_recs else '—',
        })
    df_cluster_profiles = pd.DataFrame(prof_rows)
    df_cluster_profiles['Profile'] = [_cluster_desc(r) for _, r in df_cluster_profiles.iterrows()]

    sil_str = ', '.join(f'k={k}: {v:.3f}' for k, v in sorted(sil_scores.items()))
    print(f'\nMultivariate K-Means Discourse Clustering on Full A2 Corpus (N={len(df_complete_all)}, Silhouette [{sil_str}] -> selected k={chosen_k}):')
    print(df_cluster_profiles.to_string(index=False, float_format=lambda x: f'{x:.2f}'))

    scored_groups = [
        grp['Official_Score_Pct'].dropna().to_numpy()
        for _, grp in df_complete_all.groupby('Cluster')
        if grp['Official_Score_Pct'].notna().any()
    ]
    kw_stat, kw_p = (stats.kruskal(*scored_groups) if len(scored_groups) >= 2 else (np.nan, np.nan))
    print(f'Kruskal-Wallis test of Official Score (%) across {chosen_k} discourse clusters: H={kw_stat:.3f}, p={kw_p:.3f}')

    # Flag extreme cases for manual listening (including R1 and R18 as noted in Dec 18 meeting)
    highlight_keys = {'A2-221205_01', 'A2-221205_18'}
    for col in ('Prim / 100w', 'Perplexity', "'a' share (%)"):
        highlight_keys.add(df_res.loc[df_res[col].idxmax(), 'Recording_Key'])
        highlight_keys.add(df_res.loc[df_res[col].idxmin(), 'Recording_Key'])
    df_extremes = df_res[df_res['Recording_Key'].isin(highlight_keys)][
        ['Recording', 'Cand words', 'Prim / 100w', 'Unique types', 'Perplexity', "'a' share (%)",
         'T2 Prim / 100w', 'T2 Perplexity', 'Expert 1 Cohesion', 'Top connectors']
    ]
    print('\nExtreme / Flagged Study Recordings for Manual Listening Check (incl. R1 & R18):')
    print(df_extremes.to_string(index=False, float_format=lambda x: f'{x:.2f}'))

    df_res.attrs['expert_score_corrs'] = df_exp_score_corrs
    df_res.attrs['expert_criterion_corrs'] = df_exp_crit_corrs
    df_res.attrs['student_score_corrs'] = df_stu_score_corrs
    df_res.attrs['df_corpus_all'] = df_complete_all
    df_res.attrs['df_corpus_t2'] = df_corpus_t2
    df_res.attrs['df_cluster_profiles'] = df_cluster_profiles
    df_res.attrs['df_corpus_corrs'] = df_corpus_corrs
    df_res.attrs['df_pass_fail'] = df_pass_fail
    df_res.attrs['kruskal_clusters'] = (float(kw_stat), float(kw_p))
    df_res.attrs['silhouette_scores'] = sil_scores

    # Figure 1: Study R1-R18 (2x2)
    from matplotlib.patches import Patch
    fig, axes = plt.subplots(2, 2, figsize=(16, 11.5))
    ax_a, ax_b, ax_c, ax_d = axes.ravel()

    plot_c = df_res.sort_values('Prim / 100w', ascending=True).reset_index(drop=True)
    y_c = np.arange(len(plot_c))
    has_e1 = df_res['Expert 1 Cohesion'].notna().any()
    bar_cols = [
        '#D55E00' if val == 0 else '#009E73' if val == 1 else '#4C72B0'
        for val in plot_c['Expert 1 Cohesion']
    ]
    ax_a.barh(y_c, plot_c['Prim / 100w'], color=bar_cols, alpha=0.88)
    for idx, row in plot_c.iterrows():
        ax_a.text(
            row['Prim / 100w'] + 0.25, idx,
            f"{row['Prim / 100w']:.1f}/100w (2^H={row['Perplexity']:.1f}, a={row['\'a\' share (%)']:.0f}%)",
            va='center', ha='left', fontsize=7.8,
        )
    ax_a.set_yticks(y_c, plot_c['Recording'])
    ax_a.set_xlim(0, plot_c['Prim / 100w'].max() * 1.55)
    ax_a.set_xlabel('CzeDLex Primary connectors per 100 candidate words (All Tasks)')
    ax_a.set_title('(a) All-Tasks Connector Density across R1–R18 vs. Expert 1 Cohesion')
    if has_e1:
        ax_a.legend(handles=[
            Patch(color='#009E73', label='Expert 1 = 1 (peers = 1.0)'),
            Patch(color='#D55E00', label='Expert 1 = 0 (peers = 1.0)'),
        ], loc='lower right', fontsize=8.5)

    # Panel (b): Task 2 only vs. All Tasks density scatter
    stu_keys = set(df_student_ratings['Recording'].map(recording_key)) if df_student_ratings is not None else set()
    is_stu = df_res['Recording_Key'].isin(stu_keys)
    ax_b.scatter(df_res.loc[~is_stu, 'Prim / 100w'], df_res.loc[~is_stu, 'T2 Prim / 100w'],
                 color='#4C72B0', s=55, alpha=0.85, label='Expert-only (R9–R18)')
    if is_stu.any():
        ax_b.scatter(df_res.loc[is_stu, 'Prim / 100w'], df_res.loc[is_stu, 'T2 Prim / 100w'],
                     color='#D55E00', marker='D', s=65, alpha=0.9, label='Student-rated (R1–R8)')
    lim_b = max(df_res['Prim / 100w'].max(), df_res['T2 Prim / 100w'].max()) * 1.08
    ax_b.plot([0, lim_b], [0, lim_b], '--', color='#666666', lw=1.0, alpha=0.7)
    for _, row in df_res.iterrows():
        ax_b.annotate(row['Recording'], (row['Prim / 100w'], row['T2 Prim / 100w']),
                      xytext=(4, 3), textcoords='offset points', fontsize=7.8)
    r_t2_all = stats.spearmanr(df_res['Prim / 100w'], df_res['T2 Prim / 100w']).statistic
    ax_b.set_xlabel('All Tasks (1+2+3) CzeDLex Primary / 100w')
    ax_b.set_ylabel('Task 2 only CzeDLex Primary / 100w')
    ax_b.set_title(f'(b) All Tasks vs. Task 2 Connector Density (Spearman ρ = {r_t2_all:.2f})')
    ax_b.legend(loc='upper left', fontsize=8.5)
    ax_b.grid(alpha=0.2)

    # Panel (c): Density vs. Perplexity (bubble size = unique types, color = 'a' share %)
    sc_c = ax_c.scatter(
        df_res['Prim / 100w'], df_res['Perplexity'],
        s=df_res['Unique types'] * 16,
        c=df_res["'a' share (%)"], cmap='viridis_r', vmin=15, vmax=75,
        edgecolors='#222222', linewidths=0.7, alpha=0.9,
    )
    for _, row in df_res.iterrows():
        ax_c.annotate(row['Recording'], (row['Prim / 100w'], row['Perplexity']),
                      xytext=(5, 4), textcoords='offset points', fontsize=8.0)
    fig.colorbar(sc_c, ax=ax_c, label="Share of 'a' among connectors (%)")
    ax_c.set_xlabel('All Tasks CzeDLex Primary / 100w')
    ax_c.set_ylabel('Connector Perplexity (2^H, effective repertoire size)')
    ax_c.set_title('(c) Density vs. Perplexity & Bare-"a" Dominance (size = unique types)')
    ax_c.grid(alpha=0.2)

    # Panel (d): Expert 1 Cohesion = 0 vs 1 boxplots (Density & Perplexity) or Task 2 Perplexity comparison
    if has_e1 and (df_res['Expert 1 Cohesion'] == 0).any() and (df_res['Expert 1 Cohesion'] == 1).any():
        g0_d = df_res[df_res['Expert 1 Cohesion'].eq(0)]['Prim / 100w'].to_numpy()
        g1_d = df_res[df_res['Expert 1 Cohesion'].eq(1)]['Prim / 100w'].to_numpy()
        g0_p = df_res[df_res['Expert 1 Cohesion'].eq(0)]['Perplexity'].to_numpy()
        g1_p = df_res[df_res['Expert 1 Cohesion'].eq(1)]['Perplexity'].to_numpy()
        bp_d = ax_d.boxplot(
            [g0_d, g1_d, g0_p, g1_p],
            positions=[1, 2, 4, 5],
            tick_labels=['E1=0\nDensity', 'E1=1\nDensity', 'E1=0\nPerp.', 'E1=1\nPerp.'],
            patch_artist=True, widths=0.55, showfliers=False,
        )
        for patch, c in zip(bp_d['boxes'], ['#D55E00', '#009E73', '#D55E00', '#009E73']):
            patch.set_facecolor(c)
            patch.set_alpha(0.35)
        rng = np.random.default_rng(42)
        for pos, vals, c in [(1, g0_d, '#D55E00'), (2, g1_d, '#009E73'), (4, g0_p, '#D55E00'), (5, g1_p, '#009E73')]:
            ax_d.scatter(pos + rng.uniform(-0.08, 0.08, len(vals)), vals, color=c, s=38, zorder=3)
        ax_d.axvline(3.0, color='#888888', linestyle=':', lw=1.0)
        ax_d.set_ylabel('Value (/100w or effective types 2^H)')
        ax_d.set_title('(d) Density & Perplexity by Expert 1 Binary Cohesion Score')
    else:
        ax_d.scatter(df_res['Unique types'], df_res['Perplexity'], color='#0072B2', s=60)
        for _, row in df_res.iterrows():
            ax_d.annotate(row['Recording'], (row['Unique types'], row['Perplexity']), xytext=(4, 3), textcoords='offset points', fontsize=8)
        ax_d.set_xlabel('Unique CzeDLex Primary types')
        ax_d.set_ylabel('Connector Perplexity (2^H)')
        ax_d.set_title('(d) Unique Connector Types vs. Perplexity across R1–R18')

    fig.suptitle('CzeDLex Objective Cohesion Analysis Across R1–R18 (All Tasks vs. Task 2 Only)', y=1.01, fontsize=13)
    fig.tight_layout()
    _save_figure(fig, output_dir / 'fig_cohesion_connector_analysis.pdf', dpi=150, bbox_inches='tight')
    plt.close(fig)

    # Figure 2: Full A2 Corpus Multivariate Clustering & Official Exam Outcomes (1x3)
    fig2, (cx1, cx2, cx3) = plt.subplots(1, 3, figsize=(17.5, 5.6))
    cluster_palette = ['#D55E00', '#0072B2', '#009E73', '#CC79A7']
    for cid in sorted(df_complete_all['Cluster'].unique()):
        c_sub = df_complete_all[df_complete_all['Cluster'].eq(cid)]
        c_col = cluster_palette[(cid - 1) % len(cluster_palette)]
        prof_lbl = df_cluster_profiles.loc[df_cluster_profiles['Cluster'].eq(f'C{cid}'), 'Profile'].iloc[0]
        pass_mask = c_sub['Pass'].eq(True)
        fail_mask = c_sub['Pass'].eq(False)
        unk_mask = ~c_sub['Pass'].isin([True, False])
        if pass_mask.any():
            cx1.scatter(c_sub.loc[pass_mask, 'Prim / 100w'], c_sub.loc[pass_mask, 'Perplexity'],
                        color=c_col, marker='o', s=52, alpha=0.82, label=f'C{cid}: {prof_lbl} (n={len(c_sub)})')
        if fail_mask.any():
            cx1.scatter(c_sub.loc[fail_mask, 'Prim / 100w'], c_sub.loc[fail_mask, 'Perplexity'],
                        color=c_col, marker='X', s=75, edgecolors='black', linewidths=0.7, alpha=0.95,
                        label=None if pass_mask.any() else f'C{cid}: {prof_lbl} (n={len(c_sub)})')
        if unk_mask.any():
            cx1.scatter(c_sub.loc[unk_mask, 'Prim / 100w'], c_sub.loc[unk_mask, 'Perplexity'],
                        color=c_col, marker='^', s=55, alpha=0.75,
                        label=None if (pass_mask.any() or fail_mask.any()) else f'C{cid}: {prof_lbl} (n={len(c_sub)})')
    for _, row in df_complete_all[df_complete_all['In_Study18']].iterrows():
        cx1.annotate(row['Recording'], (row['Prim / 100w'], row['Perplexity']),
                     xytext=(4, 3), textcoords='offset points', fontsize=7.5, fontweight='bold')
    cx1.set_xlabel('CzeDLex Primary / 100w (All Tasks)')
    cx1.set_ylabel('Connector Perplexity (2^H)')
    cx1.set_title(f'(a) A2 Corpus (N={len(df_complete_all)}) K-Means Discourse Clusters (X = Fail)')
    cx1.legend(loc='upper left', fontsize=7.8)
    cx1.grid(alpha=0.2)

    if not df_pass_fail.empty:
        gp = pf_df[pf_df['Pass'].eq(True)]
        gf = pf_df[pf_df['Pass'].eq(False)]
        bp_pf = cx2.boxplot(
            [gf['Perplexity'], gp['Perplexity'], gf['Unique types'], gp['Unique types']],
            positions=[1, 2, 4, 5],
            tick_labels=[f'Fail\nPerp.', f'Pass\nPerp.', f'Fail\nTypes', f'Pass\nTypes'],
            patch_artist=True, widths=0.55, showfliers=False,
        )
        for patch, c in zip(bp_pf['boxes'], ['#D55E00', '#009E73', '#D55E00', '#009E73']):
            patch.set_facecolor(c)
            patch.set_alpha(0.35)
        rng = np.random.default_rng(42)
        for pos, vals, c in [
            (1, gf['Perplexity'], '#D55E00'), (2, gp['Perplexity'], '#009E73'),
            (4, gf['Unique types'], '#D55E00'), (5, gp['Unique types'], '#009E73'),
        ]:
            cx2.scatter(pos + rng.uniform(-0.08, 0.08, len(vals)), vals, color=c, s=24, alpha=0.75, zorder=3)
        p_perp = df_pass_fail.loc[df_pass_fail['Metric'].eq('Perplexity'), 'p-value'].iloc[0]
        p_uniq = df_pass_fail.loc[df_pass_fail['Metric'].eq('Unique types'), 'p-value'].iloc[0]
        cx2.axvline(3.0, color='#888888', linestyle=':', lw=1.0)
        cx2.set_ylabel('Connector Perplexity (2^H) / Unique types')
        cx2.set_title(f'(b) Fail (n={len(gf)}) vs. Pass (n={len(gp)}): p_perp={p_perp:.3f}, p_types={p_uniq:.3f}')

    c_ids = sorted(df_complete_all['Cluster'].unique())
    c_score_groups = [
        df_complete_all.loc[df_complete_all['Cluster'].eq(cid), 'Official_Score_Pct'].dropna().to_numpy()
        for cid in c_ids
    ]
    bp_sc = cx3.boxplot(
        c_score_groups,
        positions=np.arange(1, len(c_ids) + 1),
        tick_labels=[f'C{cid}\n(n={len(g)})' for cid, g in zip(c_ids, c_score_groups)],
        patch_artist=True, widths=0.5, showfliers=False,
    )
    rng = np.random.default_rng(42)
    for idx, (patch, vals) in enumerate(zip(bp_sc['boxes'], c_score_groups)):
        c_col = cluster_palette[idx % len(cluster_palette)]
        patch.set_facecolor(c_col)
        patch.set_alpha(0.35)
        cx3.scatter(idx + 1 + rng.uniform(-0.08, 0.08, len(vals)), vals, color=c_col, s=26, alpha=0.8, zorder=3)
    cx3.axhline(60.0, color='#888888', linestyle='--', lw=1.0, label='60% pass threshold')
    cx3.set_ylabel('Official ÚJOP A2 Score (%)')
    cx3.set_title(f'(c) Official Exam Score by Cluster (Kruskal-Wallis H={kw_stat:.2f}, p={kw_p:.3f})')
    cx3.legend(loc='lower right', fontsize=8.0)

    fig2.suptitle(
        f'Full A2 Corpus Discourse Profiles & Exam Performance (N={len(df_complete_all)} Complete Exams, All Tasks)',
        y=1.02, fontsize=13,
    )
    fig2.tight_layout()
    _save_figure(fig2, output_dir / 'fig_cohesion_clustering_a2_corpus.pdf', dpi=150, bbox_inches='tight')
    plt.close(fig2)
    return df_res, df_cohesion_summary


def compare_panel_variants(
    df_student_ratings, df_expert_all, df_expert_clean,
    label_map=None, n_sims=2000, seed=43
):
    """Compare key reliability, LMM, parallel-panel, and student-expert metrics before vs. after outlier removal."""
    import tempfile
    from contextlib import redirect_stdout
    import io

    def _compute_metrics(df_exp):
        df_m, adult_m = merge_ratings(df_student_ratings, df_exp)
        min_k = int(df_exp.groupby('Recording').size().min())
        k_sizes = list(range(1, min(5, min_k) + 1))

        with tempfile.TemporaryDirectory() as tmpdir, redirect_stdout(io.StringIO()):
            pp_res = parallel_panel_reliability_analysis(
                df_student_ratings, df_exp, output_dir=Path(tmpdir),
                student_panel_sizes=list(range(1, 91)),
                expert_panel_sizes=k_sizes,
                n_sims=n_sims, seed=seed, n_boot=0,
            )

        # Expert Krippendorff alpha
        mat_t2g = df_exp.pivot_table(index='Recording_Key', columns='expert id', values='Expert_Task2_Global_Percent').to_numpy(dtype=float)
        mat_full = df_exp.pivot_table(index='Recording_Key', columns='expert id', values='Expert_Full_Exam_Percent').to_numpy(dtype=float)
        alpha_ord_t2g = krippendorff_alpha_ordinal(mat_t2g)
        alpha_int_t2g = _safe_interval_alpha(mat_t2g)
        alpha_ord_full = krippendorff_alpha_ordinal(mat_full)

        # LMM ICC
        exp_lmm_df = df_exp[['Recording', 'expert id', 'Expert_Task2_Global_Percent']].rename(
            columns={'Recording': 'recording_id', 'expert id': 'rater_id', 'Expert_Task2_Global_Percent': 'score'}
        )
        comp = _fit_lmm_variance_components(exp_lmm_df, 'Experts')
        s_sp, s_ra, s_er = comp['sigma2_speaker'], comp['sigma2_rater'], comp['sigma2_error']
        icc21 = s_sp / (s_sp + s_ra + s_er)
        icc23 = s_sp / (s_sp + (s_ra + s_er) / 3.0)
        icc24 = s_sp / (s_sp + (s_ra + s_er) / 4.0)

        # 3-expert parallel-panel & matched student m
        n_exp_rec = df_exp['Recording_Key'].nunique()
        exp_all_name = f'Experts ({n_exp_rec} recordings)'
        stu_keys = set(df_student_ratings['Recording'].map(recording_key))
        n_shared = len(stu_keys & set(df_exp['Recording_Key']))
        exp_sh_name = f'Experts ({n_shared} shared recordings)'

        def _match_m(corr_name, grp_name):
            sub_e = pp_res[pp_res['Correlation'].eq(corr_name) & pp_res['Rater Group'].eq(grp_name) & pp_res['Panel Size'].eq(3)]
            target = float(sub_e['Median Reliability'].iloc[0])
            sub_s = pp_res[pp_res['Correlation'].eq(corr_name) & pp_res['Rater Group'].eq('Students')].sort_values('Panel Size')
            matched = sub_s[sub_s['Median Reliability'].ge(target)]
            m_val = int(matched['Panel Size'].iloc[0]) if not matched.empty else np.nan
            return target, m_val

        r3_all_p, m_all_p = _match_m('Pearson', exp_all_name)
        r3_all_s, m_all_s = _match_m('Spearman', exp_all_name)
        r3_sh_p, m_sh_p = _match_m('Pearson', exp_sh_name)
        r3_sh_s, m_sh_s = _match_m('Spearman', exp_sh_name)

        # Cohesion & Pronunciation agreement
        mat_coh = df_exp.pivot_table(index='Recording_Key', columns='expert id', values='Global: Cohesion').to_numpy(dtype=float)
        mat_pron = df_exp.pivot_table(index='Recording_Key', columns='expert id', values='Global: Pronunciation').to_numpy(dtype=float)

        # Student-expert alignment & equating (Task 2 + Global)
        rec_stu = df_m.groupby('Recording')[['Overall_Proficiency', 'Adult_Score']].mean().dropna()
        stu_r = float(stats.pearsonr(rec_stu['Overall_Proficiency'], rec_stu['Adult_Score']).statistic)
        stu_rho = float(stats.spearmanr(rec_stu['Overall_Proficiency'], rec_stu['Adult_Score']).statistic)
        stu_tau = float(stats.kendalltau(rec_stu['Overall_Proficiency'], rec_stu['Adult_Score'], variant='b').statistic)
        mapped = 100.0 * (rec_stu['Overall_Proficiency'] - 1.0) / 9.0
        bias = float((rec_stu['Adult_Score'] - mapped).mean())

        return {
            'Experts (N)': float(df_exp['expert id'].nunique()),
            'Expert ratings (N)': float(len(df_exp)),
            'Expert T2+G ordinal alpha': alpha_ord_t2g,
            'Expert T2+G interval alpha': alpha_int_t2g,
            'Expert Full Exam ordinal alpha': alpha_ord_full,
            'Expert LMM ICC(2,1)': icc21,
            'Expert LMM ICC(2,3)': icc23,
            'Expert LMM ICC(2,4)': icc24,
            '3-expert Pearson (18 recs)': r3_all_p,
            'Matched students m (Pearson, 18 recs)': float(m_all_p),
            '3-expert Spearman (18 recs)': r3_all_s,
            'Matched students m (Spearman, 18 recs)': float(m_all_s),
            '3-expert Pearson (8 shared)': r3_sh_p,
            'Matched students m (Pearson, 8 shared)': float(m_sh_p),
            '3-expert Spearman (8 shared)': r3_sh_s,
            'Matched students m (Spearman, 8 shared)': float(m_sh_s),
            'Global: Cohesion exact agreement': pairwise_exact_agreement(mat_coh),
            'Global: Cohesion ordinal alpha': krippendorff_alpha_ordinal(mat_coh),
            'Global: Pronunciation exact agreement': pairwise_exact_agreement(mat_pron),
            'Global: Pronunciation ordinal alpha': krippendorff_alpha_ordinal(mat_pron),
            'Student-Expert T2+G Pearson r (N=8)': stu_r,
            'Student-Expert T2+G Spearman rho (N=8)': stu_rho,
            'Student-Expert T2+G Kendall tau-b (N=8)': stu_tau,
            'Bland-Altman mean bias (pp)': bias,
        }

    m_all = _compute_metrics(df_expert_all)
    m_clean = _compute_metrics(df_expert_clean)
    rows = []
    for metric in m_all:
        v_all = m_all[metric]
        v_clean = m_clean[metric]
        delta = v_clean - v_all if (np.isfinite(v_all) and np.isfinite(v_clean)) else np.nan
        rows.append({
            'Metric': metric,
            'All experts': v_all,
            'Outlier-filtered': v_clean,
            'Delta (filtered - all)': delta,
        })
    df_comp = pd.DataFrame(rows)
    print('Side-by-Side Comparison: All Experts vs. Outlier-Filtered Expert Panel:')
    print(df_comp.to_string(index=False, float_format=lambda x: f'{x:.3f}'))
    return df_comp
