from functools import wraps
from flask import Blueprint, render_template, request, jsonify, redirect, url_for, flash
from flask_login import login_required, current_user
from flask_babel import gettext as _
import os
import time
from urllib.parse import urlparse, urlunparse
import requests
from flask import current_app
from app import db
from app.models import (User, Group, SpeechModel, TextModel, SystemSetting, Job, Meeting, Dictation, TextTask,
                        ChatMessage, Conversation, ConversationMessage, SPEECH_LANGUAGES, TRANSCRIPT_MODES, BOOSTING_STRENGTHS,
                        group_speech_model_functions, group_text_model_functions)

admin_bp = Blueprint('admin', __name__)


def admin_required(f):
    @wraps(f)
    @login_required
    def decorated(*args, **kwargs):
        if not current_user.is_admin:
            flash(_('Access denied.'), 'danger')
            return redirect(url_for('main.transcription'))
        return f(*args, **kwargs)
    return decorated


def _dir_size(path):
    """Calculate total size of files in a directory (non-recursive for top level)."""
    total = 0
    try:
        for entry in os.scandir(path):
            if entry.is_file():
                total += entry.stat().st_size
    except (OSError, FileNotFoundError):
        pass
    return total


def _fmt_size(size_bytes):
    """Format byte size to human-readable string."""
    if size_bytes < 1024:
        return f"{size_bytes} B"
    elif size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} KB"
    elif size_bytes < 1024 * 1024 * 1024:
        return f"{size_bytes / (1024 * 1024):.1f} MB"
    else:
        return f"{size_bytes / (1024 * 1024 * 1024):.2f} GB"


@admin_bp.route('/')
@admin_required
def dashboard():
    users = User.query.order_by(User.created_at.desc()).all()
    groups = Group.query.all()
    speech_models = SpeechModel.query.all()
    text_models = TextModel.query.all()

    # Global tab data
    tz_setting = SystemSetting.query.get('timezone')
    current_timezone = tz_setting.value if tz_setting else 'Europe/Berlin'
    hist_setting = SystemSetting.query.get('default_history_days')
    default_history_days = int(hist_setting.value) if hist_setting else 30

    audio_path = current_app.config.get('AUDIO_STORAGE_PATH', '')
    upload_path = current_app.config.get('UPLOAD_FOLDER', '')
    db_url = current_app.config.get('SQLALCHEMY_DATABASE_URI', '')
    max_upload_mb = current_app.config.get('MAX_CONTENT_LENGTH', 0) // (1024 * 1024)

    stats = {
        'users': User.query.count(),
        'jobs': Job.query.count(),
        'meetings': Meeting.query.count(),
        'dictations': Dictation.query.count(),
        'text_tasks': TextTask.query.count(),
    }

    # SSO settings
    from app.sso import get_all_sso_settings
    sso_settings = get_all_sso_settings()

    # Global job list: recent jobs/meetings/dictations across all users
    from sqlalchemy import union_all, literal, text, func
    from app.utils import format_dt
    from app.routes.api import _compute_eta_seconds

    # Precompute chat processing counts to avoid N+1 queries
    _chat_counts_raw = (
        db.session.query(ChatMessage.record_type, ChatMessage.record_id, func.count())
        .filter_by(status='processing')
        .group_by(ChatMessage.record_type, ChatMessage.record_id)
        .all()
    )
    _chat_counts = {(rt, rid): cnt for rt, rid, cnt in _chat_counts_raw}

    ACTION_LABELS = {
        'rewrite': _('Rewrite'),
        'grammar': _('Grammar'),
        'translate': _('Translate'),
        'summarize': _('Summarize'),
    }

    def _build_record(record, rtype, record_type_str):
        user = db.session.get(User, record.user_id)
        # TextTasks have no audio_duration_secs/speech_model — skip ETA for them
        eta = (_compute_eta_seconds(record)
               if record.status in ('pending', 'processing') and record_type_str not in ('text_task',)
               else None)
        started = getattr(record, 'processing_started_at', None)
        if started and started.tzinfo is None:
            from datetime import timezone as tz
            started = started.replace(tzinfo=tz.utc)
        # TextTask has no speech_model; use text_model instead
        speech_model = getattr(record, 'speech_model', None)
        text_model = getattr(record, 'text_model', None)
        model_name = (speech_model.display_name if speech_model else
                      text_model.display_name if text_model else '-')
        # TextTask has no title; use action label
        title = getattr(record, 'title', None)
        if not title and hasattr(record, 'action'):
            title = ACTION_LABELS.get(record.action, record.action)
        return {
            'type': rtype,
            'record_type': record_type_str,
            'record_id': record.id,
            'title': title,
            'status': record.status,
            'user_name': user.display_name if user else '?',
            'user_email': user.email if user else '',
            'error_message': record.error_message,
            'created_at': format_dt(record.created_at),
            'created_at_raw': record.created_at,
            'speech_model': model_name,
            'eta_seconds': eta,
            'processing_started_at': started.isoformat() if started else None,
            'summary_status': getattr(record, 'summary_status', None),
            'title_status': getattr(record, 'title_status', None),
            'speaker_identify_status': getattr(record, 'speaker_identify_status', None),
            'chat_processing_count': _chat_counts.get((record_type_str, record.id), 0),
        }

    all_records = []
    for record in Job.query.order_by(Job.created_at.desc()).limit(100).all():
        all_records.append(_build_record(record, _('Transcription'), 'job'))
    for record in Meeting.query.order_by(Meeting.created_at.desc()).limit(100).all():
        all_records.append(_build_record(record, _('Meeting'), 'meeting'))
    for record in Dictation.query.order_by(Dictation.created_at.desc()).limit(100).all():
        all_records.append(_build_record(record, _('Dictation'), 'dictation'))
    for record in TextTask.query.order_by(TextTask.created_at.desc()).limit(100).all():
        all_records.append(_build_record(record, _('Text Processing'), 'text_task'))

    # Chat conversations — derive status from messages
    for conv in Conversation.query.order_by(Conversation.created_at.desc()).limit(100).all():
        user = db.session.get(User, conv.user_id)
        msgs = conv.messages.order_by(ConversationMessage.created_at.desc()).all()
        # Derive status from messages
        statuses = [m.status for m in msgs if m.role == 'assistant']
        if any(s == 'processing' for s in statuses):
            status = 'processing'
        elif any(s == 'pending' for s in statuses):
            status = 'pending'
        elif any(s == 'failed' for s in statuses):
            status = 'failed'
        elif statuses:
            status = 'completed'
        else:
            status = 'completed'
        # Get error from latest failed message
        failed_msg = next((m for m in msgs if m.role == 'assistant' and m.status == 'failed'), None)
        error_message = failed_msg.content if failed_msg and failed_msg.content else None
        text_model = db.session.get(TextModel, conv.text_model_id) if conv.text_model_id else None
        processing_count = sum(1 for s in statuses if s in ('processing', 'pending'))
        all_records.append({
            'type': _('Chat'),
            'record_type': 'conversation',
            'record_id': conv.id,
            'title': conv.title,
            'status': status,
            'user_name': user.display_name if user else '?',
            'user_email': user.email if user else '',
            'error_message': error_message,
            'created_at': format_dt(conv.created_at),
            'created_at_raw': conv.created_at,
            'speech_model': text_model.display_name if text_model else '-',
            'eta_seconds': None,
            'processing_started_at': None,
            'summary_status': None,
            'title_status': None,
            'speaker_identify_status': None,
            'chat_processing_count': processing_count,
        })

    all_records.sort(key=lambda r: r['created_at_raw'] or '', reverse=True)
    all_records = all_records[:100]

    # Build per-group function restriction maps for the template
    group_speech_fns = {}
    group_text_fns = {}
    for group in groups:
        speech_fns = {}
        rows = db.session.query(group_speech_model_functions).filter_by(group_id=group.id).all()
        for r in rows:
            speech_fns.setdefault(r.speech_model_id, []).append(r.function)
        group_speech_fns[group.id] = speech_fns

        text_fns = {}
        rows = db.session.query(group_text_model_functions).filter_by(group_id=group.id).all()
        for r in rows:
            text_fns.setdefault(r.text_model_id, []).append(r.function)
        group_text_fns[group.id] = text_fns

    return render_template('admin/dashboard.html',
                           users=users, groups=groups,
                           speech_models=speech_models, text_models=text_models,
                           group_speech_fns=group_speech_fns,
                           group_text_fns=group_text_fns,
                           current_timezone=current_timezone,
                           default_history_days=default_history_days,
                           audio_storage_path=audio_path,
                           upload_folder=upload_path,
                           database_url=db_url,
                           max_upload_mb=max_upload_mb,
                           audio_disk_usage=_fmt_size(_dir_size(audio_path)),
                           upload_disk_usage=_fmt_size(_dir_size(upload_path)),
                           stats=stats,
                           sso_settings=sso_settings,
                           speech_languages=SPEECH_LANGUAGES,
                           all_records=all_records)


# --- User Management ---

@admin_bp.route('/user', methods=['POST'])
@admin_required
def create_user():
    data = request.form
    display_name = data.get('display_name', '').strip()
    email = data.get('email', '').strip()
    password = data.get('password', '')
    is_admin = data.get('is_admin') == 'on'

    if not display_name or not email or not password:
        flash(_('All fields are required.'), 'danger')
        return redirect(url_for('admin.dashboard'))

    if User.query.filter_by(email=email).first():
        flash(_('Email address already exists.'), 'danger')
        return redirect(url_for('admin.dashboard'))

    user = User(display_name=display_name, email=email, is_admin=is_admin)
    user.set_password(password)
    db.session.add(user)
    db.session.flush()  # get user.id before committing

    # Auto-assign to default groups
    default_groups = Group.query.filter_by(is_default=True).all()
    for g in default_groups:
        user.groups.append(g)

    db.session.commit()
    flash(_('User "%(name)s" created.', name=display_name), 'success')
    return redirect(url_for('admin.dashboard'))


@admin_bp.route('/user/<int:user_id>', methods=['POST'])
@admin_required
def update_user(user_id):
    user = db.session.get(User, user_id)
    if not user:
        flash(_('User not found.'), 'danger')
        return redirect(url_for('admin.dashboard'))

    user.display_name = request.form.get('display_name', user.display_name).strip()
    user.email = request.form.get('email', user.email).strip()
    user.is_admin = request.form.get('is_admin') == 'on'
    user.is_active_user = request.form.get('is_active_user') == 'on'
    new_pw = request.form.get('password', '').strip()
    if new_pw:
        user.set_password(new_pw)

    group_ids = request.form.getlist('group_ids', type=int)
    user.groups = Group.query.filter(Group.id.in_(group_ids)).all() if group_ids else []

    db.session.commit()
    flash(_('User "%(name)s" updated.', name=user.display_name), 'success')
    return redirect(url_for('admin.dashboard'))


@admin_bp.route('/user/<int:user_id>/delete', methods=['POST'])
@admin_required
def delete_user(user_id):
    user = db.session.get(User, user_id)
    if not user:
        flash(_('User not found.'), 'danger')
        return redirect(url_for('admin.dashboard'))
    if user.id == current_user.id:
        flash(_('You cannot delete yourself.'), 'danger')
        return redirect(url_for('admin.dashboard'))
    db.session.delete(user)
    db.session.commit()
    flash(_('User deleted.'), 'success')
    return redirect(url_for('admin.dashboard'))


# --- Group Management ---

@admin_bp.route('/group', methods=['POST'])
@admin_required
def create_group():
    name = request.form.get('name', '').strip()
    description = request.form.get('description', '').strip()
    is_default = request.form.get('is_default') == 'on'
    if not name:
        flash(_('Group name required.'), 'danger')
        return redirect(url_for('admin.dashboard'))

    # If setting as default, unset other defaults
    if is_default:
        Group.query.filter_by(is_default=True).update({'is_default': False})

    dictionary_enabled = request.form.get('dictionary_enabled') == 'on'
    group = Group(name=name, description=description, is_default=is_default, dictionary_enabled=dictionary_enabled)

    # Feature toggles
    group.transcription_enabled = request.form.get('transcription_enabled') == 'on'
    group.meeting_enabled = request.form.get('meeting_enabled') == 'on'
    group.dictation_enabled = request.form.get('dictation_enabled') == 'on'
    group.text_tools_enabled = request.form.get('text_tools_enabled') == 'on'
    group.chat_enabled = request.form.get('chat_enabled') == 'on'
    group.api_keys_enabled = request.form.get('api_keys_enabled') == 'on'

    # Auto-title / auto-summary
    group.auto_title_enabled = request.form.get('auto_title_enabled') == 'on'
    group.auto_title_model_id = request.form.get('auto_title_model_id', type=int) or None
    group.auto_summary_enabled = request.form.get('auto_summary_enabled') == 'on'
    group.auto_summary_model_id = request.form.get('auto_summary_model_id', type=int) or None
    group.auto_speaker_enabled = request.form.get('auto_speaker_enabled') == 'on'
    group.auto_speaker_model_id = request.form.get('auto_speaker_model_id', type=int) or None

    # Audio save
    group.audio_save_enabled = request.form.get('audio_save_enabled') == 'on'
    group.audio_save_default = request.form.get('audio_save_default') == 'on'

    # UI
    group.hide_single_model = request.form.get('hide_single_model') == 'on'

    # Upload limit
    group.max_upload_size_mb = request.form.get('max_upload_size_mb', 0, type=int)

    # Default speech language ('' = auto-detect). Anything not on the offered
    # list falls back to auto rather than reaching the engine unchecked.
    lang = request.form.get('default_language', '').strip()
    group.default_language = lang if lang in dict(SPEECH_LANGUAGES) else ''

    speech_model_ids = request.form.getlist('speech_model_ids', type=int)
    text_model_ids = request.form.getlist('text_model_ids', type=int)
    group.speech_models = SpeechModel.query.filter(SpeechModel.id.in_(speech_model_ids)).all() if speech_model_ids else []
    group.text_models = TextModel.query.filter(TextModel.id.in_(text_model_ids)).all() if text_model_ids else []

    db.session.add(group)
    db.session.flush()

    # Save per-function model restrictions
    _save_model_functions(group)

    db.session.commit()
    flash(_('Group "%(name)s" created.', name=name), 'success')
    return redirect(url_for('admin.dashboard'))


def _save_model_functions(group):
    """Save per-function model restrictions from form data."""
    # Clear old entries
    db.session.execute(group_speech_model_functions.delete().where(
        group_speech_model_functions.c.group_id == group.id))
    db.session.execute(group_text_model_functions.delete().where(
        group_text_model_functions.c.group_id == group.id))

    # Save speech model functions
    for model in group.speech_models:
        functions = request.form.getlist(f'speech_fn_{model.id}')
        for fn in functions:
            db.session.execute(group_speech_model_functions.insert().values(
                group_id=group.id, speech_model_id=model.id, function=fn))

    # Save text model functions
    for model in group.text_models:
        functions = request.form.getlist(f'text_fn_{model.id}')
        for fn in functions:
            db.session.execute(group_text_model_functions.insert().values(
                group_id=group.id, text_model_id=model.id, function=fn))


@admin_bp.route('/group/<int:group_id>', methods=['POST'])
@admin_required
def update_group(group_id):
    group = db.session.get(Group, group_id)
    if not group:
        flash(_('Group not found.'), 'danger')
        return redirect(url_for('admin.dashboard'))

    group.name = request.form.get('name', group.name).strip()
    group.description = request.form.get('description', '').strip()
    is_default = request.form.get('is_default') == 'on'

    # If setting as default, unset other defaults
    if is_default and not group.is_default:
        Group.query.filter(Group.id != group.id, Group.is_default == True).update({'is_default': False})
    group.is_default = is_default
    group.dictionary_enabled = request.form.get('dictionary_enabled') == 'on'

    # Feature toggles
    group.transcription_enabled = request.form.get('transcription_enabled') == 'on'
    group.meeting_enabled = request.form.get('meeting_enabled') == 'on'
    group.dictation_enabled = request.form.get('dictation_enabled') == 'on'
    group.text_tools_enabled = request.form.get('text_tools_enabled') == 'on'
    group.chat_enabled = request.form.get('chat_enabled') == 'on'
    group.api_keys_enabled = request.form.get('api_keys_enabled') == 'on'

    # Auto-title / auto-summary
    group.auto_title_enabled = request.form.get('auto_title_enabled') == 'on'
    group.auto_title_model_id = request.form.get('auto_title_model_id', type=int) or None
    group.auto_summary_enabled = request.form.get('auto_summary_enabled') == 'on'
    group.auto_summary_model_id = request.form.get('auto_summary_model_id', type=int) or None
    group.auto_speaker_enabled = request.form.get('auto_speaker_enabled') == 'on'
    group.auto_speaker_model_id = request.form.get('auto_speaker_model_id', type=int) or None

    # Audio save
    group.audio_save_enabled = request.form.get('audio_save_enabled') == 'on'
    group.audio_save_default = request.form.get('audio_save_default') == 'on'

    # UI
    group.hide_single_model = request.form.get('hide_single_model') == 'on'

    # Upload limit
    group.max_upload_size_mb = request.form.get('max_upload_size_mb', 0, type=int)

    # Default speech language ('' = auto-detect). Anything not on the offered
    # list falls back to auto rather than reaching the engine unchecked.
    lang = request.form.get('default_language', '').strip()
    group.default_language = lang if lang in dict(SPEECH_LANGUAGES) else ''

    speech_model_ids = request.form.getlist('speech_model_ids', type=int)
    text_model_ids = request.form.getlist('text_model_ids', type=int)
    group.speech_models = SpeechModel.query.filter(SpeechModel.id.in_(speech_model_ids)).all() if speech_model_ids else []
    group.text_models = TextModel.query.filter(TextModel.id.in_(text_model_ids)).all() if text_model_ids else []

    # Save per-function model restrictions
    _save_model_functions(group)

    db.session.commit()
    flash(_('Group "%(name)s" updated.', name=group.name), 'success')
    return redirect(url_for('admin.dashboard'))


@admin_bp.route('/group/<int:group_id>/delete', methods=['POST'])
@admin_required
def delete_group(group_id):
    group = db.session.get(Group, group_id)
    if not group:
        flash(_('Group not found.'), 'danger')
        return redirect(url_for('admin.dashboard'))
    db.session.execute(group_speech_model_functions.delete().where(
        group_speech_model_functions.c.group_id == group.id))
    db.session.execute(group_text_model_functions.delete().where(
        group_text_model_functions.c.group_id == group.id))
    db.session.delete(group)
    db.session.commit()
    flash(_('Group deleted.'), 'success')
    return redirect(url_for('admin.dashboard'))


# --- Speech Model Management ---

def _set_decoder_options(model):
    enabled = model.provider == 'whisper_local' and request.form.get('supports_transcript_mode') == 'on'
    mode = request.form.get('default_transcript_mode', 'verbatim') if enabled else 'verbatim'
    if mode not in TRANSCRIPT_MODES:
        flash(_('Choose verbatim or clean as the default transcript mode.'), 'danger')
        return False
    boost = (model.provider == 'whisper_local' and not enabled
             and request.form.get('supports_prompt') == 'on' and request.form.get('word_boosting') == 'on')
    strength = request.form.get('boosting_strength', 'medium') if boost else 'medium'
    if strength not in BOOSTING_STRENGTHS:
        flash(_('Choose low, medium or high for word boosting.'), 'danger')
        return False
    model.word_boosting = boost
    model.boosting_strength = strength
    model.supports_transcript_mode = enabled
    model.default_transcript_mode = mode
    return True


@admin_bp.route('/speech-model', methods=['POST'])
@admin_required
def create_speech_model():
    model = SpeechModel(
        name=request.form.get('name', '').strip(),
        display_name=request.form.get('display_name', '').strip(),
        provider=request.form.get('provider', ''),
        endpoint_url=request.form.get('endpoint_url', '').strip(),
        api_key=request.form.get('api_key', '').strip(),
        model_id=request.form.get('model_id', '').strip(),
        azure_deployment=request.form.get('azure_deployment', '').strip(),
        azure_api_version=request.form.get('azure_api_version', '').strip(),
        speaker_mode=request.form.get('speaker_mode', 'single'),
        supports_prompt=request.form.get('supports_prompt') == 'on',
        supports_timestamps=request.form.get('supports_timestamps') == 'on',
        supports_diarize=request.form.get('supports_diarize') == 'on',
        max_file_size_mb=request.form.get('max_file_size_mb', 0, type=int),
        max_duration_secs=request.form.get('max_duration_secs', 0, type=int),
        max_upload_size_mb=request.form.get('max_upload_size_mb', 0, type=int),
        max_upload_duration_secs=request.form.get('max_upload_duration_secs', 0, type=int),
        request_timeout_secs=request.form.get('request_timeout_secs', 600, type=int),
        use_speaker_references=request.form.get('use_speaker_references') == 'on',
        max_parallel_tasks=request.form.get('max_parallel_tasks', 0, type=int),
        processing_speed=request.form.get('processing_speed', 0, type=float),
        is_active=request.form.get('is_active') == 'on'
    )
    if not _set_decoder_options(model):
        return redirect(url_for('admin.dashboard'))
    db.session.add(model)
    db.session.commit()
    flash(_('Speech model "%(name)s" created.', name=model.name), 'success')
    return redirect(url_for('admin.dashboard'))


@admin_bp.route('/speech-model/<int:model_id>', methods=['POST'])
@admin_required
def update_speech_model(model_id):
    model = db.session.get(SpeechModel, model_id)
    if not model:
        flash(_('Model not found.'), 'danger')
        return redirect(url_for('admin.dashboard'))

    model.name = request.form.get('name', model.name).strip()
    model.display_name = request.form.get('display_name', model.display_name).strip()
    model.provider = request.form.get('provider', model.provider)
    model.endpoint_url = request.form.get('endpoint_url', '').strip()
    model.model_id = request.form.get('model_id', '').strip()
    model.azure_deployment = request.form.get('azure_deployment', '').strip()
    model.azure_api_version = request.form.get('azure_api_version', '').strip()
    model.speaker_mode = request.form.get('speaker_mode', model.speaker_mode)
    if not _set_decoder_options(model):
        db.session.rollback()
        return redirect(url_for('admin.dashboard'))
    model.supports_prompt = request.form.get('supports_prompt') == 'on'
    model.supports_timestamps = request.form.get('supports_timestamps') == 'on'
    model.supports_diarize = request.form.get('supports_diarize') == 'on'
    model.max_file_size_mb = request.form.get('max_file_size_mb', 0, type=int)
    model.max_duration_secs = request.form.get('max_duration_secs', 0, type=int)
    model.max_upload_size_mb = request.form.get('max_upload_size_mb', 0, type=int)
    model.max_upload_duration_secs = request.form.get('max_upload_duration_secs', 0, type=int)
    model.request_timeout_secs = request.form.get('request_timeout_secs', 600, type=int)
    model.use_speaker_references = request.form.get('use_speaker_references') == 'on'
    model.max_parallel_tasks = request.form.get('max_parallel_tasks', 0, type=int)
    model.processing_speed = request.form.get('processing_speed', 0, type=float)
    model.is_active = request.form.get('is_active') == 'on'
    new_key = request.form.get('api_key', '').strip()
    if new_key:
        model.api_key = new_key

    db.session.commit()
    flash(_('Speech model "%(name)s" updated.', name=model.name), 'success')
    return redirect(url_for('admin.dashboard'))


def _derive_openai_base(endpoint_url: str) -> str:
    """Derive the OpenAI-style base (ending at /v1) from any endpoint like
    http://host/v1/audio/transcriptions → http://host/v1.
    Falls back to the host root if no /v1 is found."""
    if not endpoint_url:
        return ''
    p = urlparse(endpoint_url)
    parts = [seg for seg in p.path.split('/') if seg]
    if 'v1' in parts:
        idx = parts.index('v1')
        new_path = '/' + '/'.join(parts[:idx + 1])
    else:
        new_path = '/v1'
    return urlunparse((p.scheme, p.netloc, new_path, '', '', ''))


def _test_speech_connection(model):
    if not model.endpoint_url:
        return False, _('No endpoint URL configured.'), 0
    start = time.time()
    try:
        if model.provider == 'azure':
            if not model.azure_api_version:
                return False, _('azure_api_version missing.'), 0
            url = f"{model.endpoint_url.rstrip('/')}/openai/deployments?api-version={model.azure_api_version}"
            headers = {'api-key': model.api_key} if model.api_key else {}
            r = requests.get(url, headers=headers, timeout=8)
        else:
            base = _derive_openai_base(model.endpoint_url)
            url = f"{base}/models"
            headers = {'Authorization': f'Bearer {model.api_key}'} if model.api_key else {}
            r = requests.get(url, headers=headers, timeout=8)
        latency = int((time.time() - start) * 1000)
        if r.status_code == 200:
            return True, _('OK (%(code)s)', code=r.status_code), latency
        if r.status_code in (401, 403):
            return False, _('Reachable, but auth error (%(code)s). Check API key.', code=r.status_code), latency
        return False, f'HTTP {r.status_code}: {r.text[:200]}', latency
    except requests.exceptions.ConnectTimeout:
        return False, _('Timeout while establishing connection.'), int((time.time() - start) * 1000)
    except requests.exceptions.ConnectionError as e:
        return False, _('Connection failed: %(err)s', err=str(e)[:200]), int((time.time() - start) * 1000)
    except Exception as e:
        return False, _('Error: %(err)s', err=str(e)[:200]), int((time.time() - start) * 1000)


def _test_text_connection(model):
    if not model.endpoint_url:
        return False, _('No endpoint URL configured.'), 0
    start = time.time()
    try:
        if model.provider == 'azure':
            if not model.azure_api_version:
                return False, _('azure_api_version missing.'), 0
            url = f"{model.endpoint_url.rstrip('/')}/openai/deployments?api-version={model.azure_api_version}"
            headers = {'api-key': model.api_key} if model.api_key else {}
            r = requests.get(url, headers=headers, timeout=8)
        elif model.provider == 'ollama':
            url = f"{model.endpoint_url.rstrip('/')}/api/tags"
            r = requests.get(url, timeout=8)
        else:  # openai-compatible
            base = _derive_openai_base(model.endpoint_url)
            url = f"{base}/models"
            headers = {'Authorization': f'Bearer {model.api_key}'} if model.api_key else {}
            r = requests.get(url, headers=headers, timeout=8)
        latency = int((time.time() - start) * 1000)
        if r.status_code == 200:
            return True, _('OK (%(code)s)', code=r.status_code), latency
        if r.status_code in (401, 403):
            return False, _('Reachable, but auth error (%(code)s). Check API key.', code=r.status_code), latency
        return False, f'HTTP {r.status_code}: {r.text[:200]}', latency
    except requests.exceptions.ConnectTimeout:
        return False, _('Timeout while establishing connection.'), int((time.time() - start) * 1000)
    except requests.exceptions.ConnectionError as e:
        return False, _('Connection failed: %(err)s', err=str(e)[:200]), int((time.time() - start) * 1000)
    except Exception as e:
        return False, _('Error: %(err)s', err=str(e)[:200]), int((time.time() - start) * 1000)


@admin_bp.route('/speech-model/<int:model_id>/test', methods=['POST'])
@admin_required
def test_speech_model(model_id):
    model = db.session.get(SpeechModel, model_id)
    if not model:
        return jsonify({'ok': False, 'message': _('Model not found.')}), 404
    ok, msg, latency = _test_speech_connection(model)
    return jsonify({'ok': ok, 'message': msg, 'latency_ms': latency,
                    'endpoint': model.endpoint_url, 'provider': model.provider})


@admin_bp.route('/text-model/<int:model_id>/test', methods=['POST'])
@admin_required
def test_text_model(model_id):
    model = db.session.get(TextModel, model_id)
    if not model:
        return jsonify({'ok': False, 'message': _('Model not found.')}), 404
    ok, msg, latency = _test_text_connection(model)
    return jsonify({'ok': ok, 'message': msg, 'latency_ms': latency,
                    'endpoint': model.endpoint_url, 'provider': model.provider})


@admin_bp.route('/speech-model/<int:model_id>/delete', methods=['POST'])
@admin_required
def delete_speech_model(model_id):
    model = db.session.get(SpeechModel, model_id)
    if not model:
        flash(_('Model not found.'), 'danger')
        return redirect(url_for('admin.dashboard'))
    db.session.delete(model)
    db.session.commit()
    flash(_('Speech model deleted.'), 'success')
    return redirect(url_for('admin.dashboard'))


# --- Text Model Management ---

@admin_bp.route('/text-model', methods=['POST'])
@admin_required
def create_text_model():
    model = TextModel(
        name=request.form.get('name', '').strip(),
        display_name=request.form.get('display_name', '').strip(),
        provider=request.form.get('provider', ''),
        endpoint_url=request.form.get('endpoint_url', '').strip(),
        api_key=request.form.get('api_key', '').strip(),
        model_id=request.form.get('model_id', '').strip(),
        azure_deployment=request.form.get('azure_deployment', '').strip(),
        azure_api_version=request.form.get('azure_api_version', '').strip(),
        request_timeout_secs=request.form.get('request_timeout_secs', 300, type=int),
        max_parallel_tasks=request.form.get('max_parallel_tasks', 0, type=int),
        is_active=request.form.get('is_active') == 'on'
    )
    db.session.add(model)
    db.session.commit()
    flash(_('Text model "%(name)s" created.', name=model.name), 'success')
    return redirect(url_for('admin.dashboard'))


@admin_bp.route('/text-model/<int:model_id>', methods=['POST'])
@admin_required
def update_text_model(model_id):
    model = db.session.get(TextModel, model_id)
    if not model:
        flash(_('Model not found.'), 'danger')
        return redirect(url_for('admin.dashboard'))

    model.name = request.form.get('name', model.name).strip()
    model.display_name = request.form.get('display_name', model.display_name).strip()
    model.provider = request.form.get('provider', model.provider)
    model.endpoint_url = request.form.get('endpoint_url', '').strip()
    model.model_id = request.form.get('model_id', '').strip()
    model.azure_deployment = request.form.get('azure_deployment', '').strip()
    model.azure_api_version = request.form.get('azure_api_version', '').strip()
    model.request_timeout_secs = request.form.get('request_timeout_secs', 300, type=int)
    model.max_parallel_tasks = request.form.get('max_parallel_tasks', 0, type=int)
    model.is_active = request.form.get('is_active') == 'on'
    new_key = request.form.get('api_key', '').strip()
    if new_key:
        model.api_key = new_key

    db.session.commit()
    flash(_('Text model "%(name)s" updated.', name=model.name), 'success')
    return redirect(url_for('admin.dashboard'))


@admin_bp.route('/text-model/<int:model_id>/delete', methods=['POST'])
@admin_required
def delete_text_model(model_id):
    model = db.session.get(TextModel, model_id)
    if not model:
        flash(_('Model not found.'), 'danger')
        return redirect(url_for('admin.dashboard'))
    db.session.delete(model)
    db.session.commit()
    flash(_('Text model deleted.'), 'success')
    return redirect(url_for('admin.dashboard'))


# --- Global Settings ---

@admin_bp.route('/global', methods=['POST'])
@admin_required
def update_global():
    tz = request.form.get('timezone', 'Europe/Berlin').strip()
    setting = SystemSetting.query.get('timezone')
    if setting:
        setting.value = tz
    else:
        db.session.add(SystemSetting(key='timezone', value=tz))

    # Default history retention
    hist_val = request.form.get('default_history_days')
    if hist_val is not None:
        hist_val = hist_val.strip()
        # '0' = unlimited, otherwise positive integer
        if hist_val == '0' or (hist_val.isdigit() and int(hist_val) > 0):
            hist_setting = SystemSetting.query.get('default_history_days')
            if hist_setting:
                hist_setting.value = hist_val
            else:
                db.session.add(SystemSetting(key='default_history_days', value=hist_val))

    db.session.commit()
    flash(_('Global settings saved.'), 'success')
    return redirect(url_for('admin.dashboard'))


# --- Job Cancellation ---

@admin_bp.route('/job/<record_type>/<int:record_id>/cancel', methods=['POST'])
@admin_required
def cancel_job(record_type, record_id):
    # Special handling for chat conversations
    if record_type == 'conversation':
        conv = db.session.get(Conversation, record_id)
        if not conv:
            flash(_('Chat not found.'), 'warning')
            return redirect(url_for('admin.dashboard'))
        processing_msgs = ConversationMessage.query.filter(
            ConversationMessage.conversation_id == conv.id,
            ConversationMessage.status.in_(['processing', 'pending'])
        ).all()
        for msg in processing_msgs:
            msg.status = 'failed'
            msg.content = _('Cancelled by administrator')
        db.session.commit()
        flash(_('%(count)s chat message(s) cancelled.', count=len(processing_msgs)), 'success')
        return redirect(url_for('admin.dashboard'))

    model_map = {'job': Job, 'meeting': Meeting, 'dictation': Dictation, 'text_task': TextTask}
    model_cls = model_map.get(record_type)
    if not model_cls:
        flash(_('Invalid type.'), 'danger')
        return redirect(url_for('admin.dashboard'))

    record = db.session.get(model_cls, record_id)
    if not record or record.status not in ('pending', 'processing'):
        flash(_('Job not found or already completed.'), 'warning')
        return redirect(url_for('admin.dashboard'))

    if record.celery_task_id:
        from app.celery_app import celery
        celery.control.revoke(record.celery_task_id, terminate=True)

    record.status = 'failed'
    record.error_message = _('Cancelled by administrator')
    db.session.commit()
    flash(_('Job cancelled.'), 'success')
    return redirect(url_for('admin.dashboard'))


# --- Sub-Task Cancellation ---

@admin_bp.route('/job/<record_type>/<int:record_id>/cancel-subtask', methods=['POST'])
@admin_required
def cancel_subtask(record_type, record_id):
    model_map = {'job': Job, 'meeting': Meeting}
    model_cls = model_map.get(record_type)
    subtask = request.form.get('subtask')
    if not model_cls or subtask not in ('title', 'summary', 'speaker', 'chat'):
        flash(_('Invalid type or sub-task.'), 'danger')
        return redirect(url_for('admin.dashboard'))

    record = db.session.get(model_cls, record_id)
    if not record:
        flash(_('Job not found.'), 'warning')
        return redirect(url_for('admin.dashboard'))

    if subtask == 'title' and record.title_status == 'processing':
        record.title_status = 'cancelled'
        db.session.commit()
        flash(_('Title generation cancelled.'), 'success')
    elif subtask == 'summary' and record.summary_status == 'processing':
        record.summary_status = 'cancelled'
        db.session.commit()
        flash(_('Summary cancelled.'), 'success')
    elif subtask == 'speaker' and record.speaker_identify_status == 'processing':
        record.speaker_identify_status = 'cancelled'
        db.session.commit()
        flash(_('Speaker identification cancelled.'), 'success')
    elif subtask == 'chat':
        processing_msgs = ChatMessage.query.filter_by(
            record_type=record_type, record_id=record_id, status='processing'
        ).all()
        for msg in processing_msgs:
            msg.status = 'failed'
            msg.content = _('Cancelled by administrator')
        db.session.commit()
        flash(_('%(count)s chat message(s) cancelled.', count=len(processing_msgs)), 'success')
    else:
        flash(_('Sub-task is not running or already completed.'), 'warning')

    return redirect(url_for('admin.dashboard'))


# --- SSO Settings ---

@admin_bp.route('/sso', methods=['POST'])
@admin_required
def update_sso():
    from app.sso import save_sso_settings
    save_sso_settings(request.form)
    flash(_('Single Sign-On settings saved.'), 'success')
    return redirect(url_for('admin.dashboard'))
