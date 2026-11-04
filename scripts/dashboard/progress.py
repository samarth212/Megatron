"""Translate native objective state into a small, honest operator timeline."""
from .storage import read_json, tail_events

STEPS = ['preparing', 'investigating', 'verifying', 'reporting', 'review']
LABELS = {'preparing': 'Preparing the investigation', 'investigating': 'Investigating the approved target',
    'verifying': 'Independently checking the evidence', 'reporting': 'Writing the assessment',
    'review': 'Ready for your review'}
ACTIVE = {'queued','launching','checking','waiting','running','stopping'}
NOT_STARTED = {'not_started','not_configured'}
TERMINAL = {'terminated','canceled','ready_for_review', 'completed_scope', 'failed', 'error', 'timed_out', 'timeout',
    'stalled', 'cancelled', 'interrupted', 'needs_attention'}


def progress(job, workflow):
    plan = read_json(job.workspace, 'plan/opplan.json', {})
    rows = plan.get('objectives', [])
    events = tail_events(job.workspace, 'events.jsonl')
    phase = workflow.get('phase', 'unavailable')
    if phase not in ACTIVE | NOT_STARTED | TERMINAL: phase = 'unavailable'
    if phase in NOT_STARTED:
        step = 'preparing'
    elif phase in {'ready_for_review', 'completed_scope'}:
        step = 'review'
    elif any(r.get('workflow_stage') == 'report' for r in rows):
        verified = [r for r in rows if r.get('workflow_stage') == 'verify']
        step = 'reporting' if verified and all(r.get('status') == 'completed' for r in verified) else 'verifying'
    elif any(r.get('workflow_stage') == 'validate' for r in rows):
        step = 'investigating'
    else:
        step = 'preparing'
    labels = {'waiting': 'Running', 'checking': 'Running', 'launching': 'Starting',
        'stopping': 'Stopping', 'ready_for_review': 'Finished', 'completed_scope': 'Finished',
        'cancelled': 'Stopped', 'interrupted': 'Stopped', 'unavailable': 'Status unavailable'}
    labels.update({'not_started':'Not started','not_configured':'Not started','queued':'Queued',
        'running':'Running','terminated':'Stopped','canceled':'Stopped'})
    temporal = labels.get(phase, 'Needs attention' if phase in TERMINAL else 'Status unavailable')
    stop_requested = workflow.get('stop_requested') is True or phase == 'stopping'
    if stop_requested and phase in ACTIVE: temporal = 'Stopping'
    activity = []
    for stage, label in [('scope', 'Approved scope recorded'), ('validate', 'Investigation completed'),
                         ('verify', 'Independent verification completed'), ('report', 'Report preparation completed')]:
        selected = [r for r in rows if r.get('workflow_stage') == stage]
        if selected and all(r.get('status') == 'completed' for r in selected):
            activity.append({'id': stage, 'message': label})
    if phase in {'ready_for_review', 'completed_scope'}:
        activity.append({'id': 'finalized', 'message': 'Final checks passed. Your review is next.'})
    elif phase in TERMINAL:
        activity.append({'id': 'stopped', 'message': 'The run ended before final approval. Review the saved work and diagnostics.'})
    if phase in NOT_STARTED: activity = []
    latest = next((e.get('ts') for e in reversed(events) if isinstance(e.get('ts'), (int, float))), None)
    config = read_json(job.directory, 'gateway/config.json', {})
    model = read_json(job.directory, 'gateway/state/model-counts.json', {})
    target = read_json(job.directory, 'gateway/state/target-counts.json', {})
    message = ({'cancelled':'Investigation stopped','interrupted':'Investigation stopped',
        'timed_out':'Time limit reached','timeout':'Time limit reached',
        'stalled':'Investigation stopped making progress','failed':'Investigation could not finish',
        'error':'Investigation could not finish','needs_attention':'Investigation needs attention',
        'not_started':'This job has not been started','not_configured':'This job has not been started',
        'unavailable':'Last saved step: '+LABELS[step]}.get(phase,LABELS[step]))
    return {'step': step, 'message': message, 'temporal_status': temporal, 'phase': phase,
        'terminal': phase in TERMINAL, 'can_stop': phase in ACTIVE and not stop_requested, 'stop_requested':stop_requested,
        'activity': activity, 'last_activity_at': latest,
        'model': config.get('model'), 'limits': {k: config.get(k) for k in
            ['max_model_calls', 'max_target_requests', 'max_donor_reads', 'max_seconds']},
        'usage': {'model_calls': model.get('forwarded'), 'target_requests': target.get('forwarded'),
            'donor_reads': target.get('donor_reads')},
        'deadline': read_json(job.directory, 'gateway/launch-deadline.json', {}).get('deadline')}
