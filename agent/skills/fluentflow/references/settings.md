## Settings and model Keys

Read before changing: `get_settings` returns all ten saved options (null = never
saved), what a task really gets when it names none (`in_effect`, including the
text model), whether each provider has a Key (never the Key), the data and model
folders, the port, the install folder, the app version and the note style's version.
`get_service_info` answers what is running (busy, what each task is doing, the
speaker engine) and nothing about changing it.

Change an option with `update_settings`. Say what you are about to change and
why first; these decide cost and results. The answer's `changed` has each
field's `from` and `to`: read them back to the user, and say the old value if
they want it back. Use the page's words for the values: 电脑占用 (省着用/留出余量/
不限制), 处理偏好 (画质优先/省空间), 服务商 and AI 模型, 说话人区分, 处理完成后自动
导出到飞书, 飞书导出路线, 飞书文件夹, 笔记跟随播放.

Keys never go through the conversation: a Key pasted here stays in the
transcript. Ask the user to save it in the file `get_settings` names for that
provider (its `key_files`, under the data folder's `keys/`) and call
`set_model_key` with `source="file:<that path>"`; any other file is refused, so
no unrelated local secret can be turned into a provider Key. `source="env:NAME"`
works only for that provider's own variable (`DEEPSEEK_API_KEY` and the like)
in the repository `.env` or in the environment FluentFlow starts with; changing
a value `.env` already had takes a service restart, while a new name added to
`.env` is picked up now. `source` is required: an explicit `""` deletes the
saved Key, while leaving it out is refused. The request takes only `provider`
and `source`; send nothing else, and never a Key in a field. If a variable
still holds a Key, the answer's `from_environment` says it keeps working. Then
`check_model_key` says in plain Chinese whether it works; Anthropic's check
sends one token (a fraction of a cent), the others are free. Ask before
replacing a Key that is already configured.

Change how notes are written with `note_style`: `action="read"` first (rules,
version, history, where rules came from), then write the complete new rules
yourself from the user's edits or examples, show them what changes and from
what, and only on their agreement `action="save"` with the `base_version` you
read. A stale version is refused: read again and merge. `action="restore"` puts
back a history name or the product default.

Move the data or the speech-model folder with `get_environment`, then
`update_environment` (`data_dir`, `model_dir`; an explicit `""` puts the default
back). Choose dedicated subfolders, never a volume root, user home or shared
system directory. A null revert argument means the old location cannot be
selected again. Say what moves and that it waits for a restart, then ask the user to
restart FluentFlow: a running service keeps the folders it started with whatever
`.env` says now, and this conversation cannot restart it. The port is read only:
changing it means running the installer again (it re-registers the tools), not
editing `.env`.
