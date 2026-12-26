"""Stories page: what is worn today, getting ready (positions and feel), and playing a story."""
from __future__ import annotations

import os
import subprocess
import sys
import tkinter as tk
from tkinter import ttk

from ...session import story as book
from ...session import storyplay
from ...session import toys as toybox
from ...session.ready import PARTS as READY_PARTS
from ..story_display import StoryDisplay
from ..theme import C, F, S
from ..widgets import Card
from .base import Page, wrap_label

LOOKS = {'pass': ('PASS', 'success'), 'fail': ('NOT YET', 'danger'), 'skipped': ('skipped', 'muted')}


class StoriesPage(Page):
    def build(self):
        self.display: StoryDisplay | None = None
        self.last: dict = {}
        self._build_story()
        self.gap()
        self._build_ready()
        self.gap()
        self._build_toys()
        self.app.on('session', self.on_session)
        self.app.on('audio', self.on_audio)
        self.rescan()

    # ------------------------------------------------------------ a story
    def _build_story(self):
        card = Card(self.body, 'Story', 'Hold B2 for two seconds to refuse, press it three times when you come, '
                                        'hold B1 to stop.')
        card.pack(fill='x')
        self.stop_button = ttk.Button(card.actions, text='Stop', style='Danger.TButton', command=self.stop)
        self.stop_button.pack(side='right')
        self.start_button = ttk.Button(card.actions, text='Start', style='Accent.TButton', command=self.start)
        self.start_button.pack(side='right', padx=(0, S(8)))
        row = ttk.Frame(card.body, style='Card.TFrame')
        row.pack(fill='x')
        self.title = tk.StringVar()
        self.titles = ttk.Combobox(row, textvariable=self.title, state='readonly', width=36)
        self.titles.pack(side='left')
        self.titles.bind('<<ComboboxSelected>>', lambda e: self.check())
        self.again_button = ttk.Button(row, text='Go on where it stopped', command=self.go_on)
        self.again_button.pack(side='left', padx=(S(8), 0))
        self.skip_button = ttk.Button(row, text='Skip this part', command=self.app.hub.story_skip)
        self.skip_button.pack(side='left', padx=(S(8), 0))
        self.state_text = tk.StringVar()
        wrap_label(card.body, textvariable=self.state_text, style='Card.TLabel', fill='x', pady=(S(8), 0))
        row = ttk.Frame(card.body, style='Card.TFrame')
        row.pack(fill='x', pady=(S(8), 0))
        self.record_button = ttk.Button(row, text='Record the voice', command=self.record)
        self.record_button.pack(side='left')
        self.voice_text = tk.StringVar()
        ttk.Label(row, textvariable=self.voice_text, style='Card.TLabel').pack(side='left', padx=(S(10), 0))
        self.voice_note = tk.StringVar()
        wrap_label(card.body, textvariable=self.voice_note, style='Faint.Card.TLabel', fill='x', pady=(S(4), 0))
        self.check_text = tk.StringVar()
        wrap_label(card.body, textvariable=self.check_text, fill='x', pady=(S(4), 0))
        row = ttk.Frame(card.body, style='Card.TFrame')
        row.pack(fill='x', pady=(S(10), 0))
        ttk.Label(row, text='What should change', style='Card.TLabel').pack(side='left')
        self.note = tk.StringVar()
        entry = ttk.Entry(row, textvariable=self.note)
        entry.pack(side='left', fill='x', expand=True, padx=(S(10), 0))
        entry.bind('<Return>', lambda e: self.save_note())
        entry.bind('<FocusOut>', lambda e: self.save_note())
        self.verdict_text = tk.StringVar()
        for text, verdict in (('Keep', 'keep'), ('Change', 'change'), ('Remove', 'remove')):
            ttk.Button(row, text=text, style='Ghost.TButton',
                       command=lambda v=verdict: self.judge(v)).pack(side='left', padx=(S(6), 0))
        row = ttk.Frame(card.body, style='Card.TFrame')
        row.pack(fill='x', pady=(S(8), 0))
        for text, command in (('Add a copied story', self.paste), ('Open the folder', self.open_folder),
                              ('Bring back removed', self.bring_back), ('Copy the report', self.copy_report)):
            ttk.Button(row, text=text, style='Ghost.TButton', command=command).pack(side='left', padx=(0, S(8)))
        self.done_text = tk.StringVar()
        ttk.Label(row, textvariable=self.done_text, style='Faint.Card.TLabel').pack(side='left')
        wrap_label(card.body, 'The report has the measurements and what the devices did, never a line of a story.',
                   style='Faint.Card.TLabel', fill='x', pady=(S(4), 0))

    def rescan(self):
        verdicts = storyplay.notes()
        titles = [t for t in book.shelf() if verdicts.get(t, {}).get('verdict') != 'remove']
        self.titles.configure(values=titles)
        if self.title.get() not in titles:
            self.title.set(titles[0] if titles else '')
        self.check()
        self.show_story(self.app.hub.story_status())
        self.show_ready(self.app.hub.getting_ready_status())
        self.fill_toys()

    on_show = rescan

    def record(self):
        try:
            self.show_voice(self.app.hub.story_voice(self.title.get(), record=True))
        except Exception as exc:
            self.app.set_error(f'The voice can\'t be recorded now: {exc}')

    def show_voice(self, state=None):
        title = self.title.get()
        try:
            state = state or self.app.hub.story_voice(title)
        except Exception:
            self.voice_text.set('')
            return
        total, ready = state['total'], state['ready']
        name = {'chatterbox': 'Chatterbox', 'kokoro': 'Kokoro'}.get(state.get('engine'), 'No voice')
        self.voice_text.set(f'{name}: all {total} lines recorded' if ready == total
                            else f'{name}: {ready} of {total} lines recorded')
        self.record_button.configure(state='disabled' if ready == total else 'normal')
        slow = state.get('engine') == 'chatterbox' and state.get('device') == 'cpu' and ready < total
        self.voice_note.set(
            'It runs on the processor now, which is slow. Unload the AI model, then switch the engine to Cues only and '
            'back to Chatterbox on the Voice page.' if slow
            else '' if ready == total or state.get('tts') else str(state.get('detail') or 'The voice is not ready.'))

    def on_audio(self, topic, _data):
        if topic in ('play.prepared', 'play.state', 'play.voice'):
            self.show_voice()

    def check(self):
        title = self.title.get()
        self.show_voice()
        entry = storyplay.notes().get(title, {})
        self.note.set(entry.get('note', ''))
        verdict = {'keep': 'You kept it.', 'change': 'You want it changed.'}.get(entry.get('verdict'), '')
        if not title:
            self.check_text.set('No story yet.')
            return
        try:
            result = self.app.hub.story_check(title)
        except Exception as exc:
            self.check_text.set(f"Can't check it yet: {exc}")
            return
        lines = (["It can't be played yet:"] + [f'• {p}' for p in result['problems']] if result['problems']
                 else [f"Checked: {result['summary']}."])
        lines += [f'Note: {h}' for h in result['hints']]
        if verdict:
            lines.append(verdict)
        tried = storyplay.ideas().get(title, {}).values()
        for answer, words in (('yes', 'You want again'), ('no', 'Never again'), ('', 'Tried, not judged yet')):
            named = [i['idea'] for i in tried if i.get('again') == answer]
            if named:
                lines.append(f"{words}: {'; '.join(named)}.")
        self.check_text.set('\n'.join(lines))

    def _go(self, scene=''):
        try:
            self.app.hub.start_story(self.title.get(), scene)
        except Exception as exc:
            self.app.set_error(f'The story could not start: {exc}')
            return
        self.app.clear_error()
        self.show_story(self.app.hub.story_status())

    def start(self):
        self._go()

    def go_on(self):
        self._go(self.last.get('scene', ''))

    def stop(self):
        self.app.hub.stop_device_test()

    def judge(self, verdict):
        if self.title.get():
            storyplay.set_verdict(self.title.get(), verdict, self.note.get().strip())
            self.done_text.set({'keep': 'Kept.', 'change': 'Noted.', 'remove': 'Removed from the list.'}[verdict])
            self.rescan()

    def save_note(self):
        title, text = self.title.get(), self.note.get().strip()
        if title and text != storyplay.notes().get(title, {}).get('note', ''):
            storyplay.set_verdict(title, note=text)
            self.done_text.set('Noted.')

    def bring_back(self):
        for title, entry in storyplay.notes().items():
            if entry.get('verdict') == 'remove':
                storyplay.set_verdict(title, '')
        for title, tried in storyplay.ideas().items():
            for scene, entry in tried.items():
                if entry.get('again') == 'no':
                    storyplay.note_idea(title, scene, again='')
        self.rescan()

    def paste(self):
        try:
            story = book.keep(self.app.root.clipboard_get())
        except (tk.TclError, ValueError, OSError) as exc:
            self.app.set_error(f'Nothing added: {exc or "the clipboard is empty"}')
            return
        self.app.clear_error()
        if storyplay.notes().get(story.title, {}).get('verdict') == 'remove':
            storyplay.set_verdict(story.title, '')
        self.title.set(story.title)
        self.done_text.set(f'Added "{story.title}".')
        self.rescan()

    def open_folder(self):
        folder = book.folder()
        try:
            folder.mkdir(parents=True, exist_ok=True)
            if sys.platform == 'win32':
                os.startfile(str(folder))          # noqa: S606 - opens Explorer on the user's own folder
            else:
                subprocess.Popen(['xdg-open', str(folder)])
        except Exception as exc:
            self.app.set_error(f'Could not open {folder}: {exc}')

    def copy_report(self):
        self.app.root.clipboard_clear()
        self.app.root.clipboard_append(storyplay.report())
        self.done_text.set('Copied. Paste it into the chat.')

    def show_story(self, snap):
        running = bool(snap.get('running'))
        if snap.get('scene'):
            self.last = snap
        busy = self._busy()
        self.start_button.configure(state='disabled' if busy else 'normal')
        self.stop_button.configure(state='normal' if running else 'disabled')
        self.skip_button.configure(state='normal' if running else 'disabled')
        stopped = bool(self.last.get('error')) and self.last.get('title') == self.title.get()
        self.again_button.configure(state='normal' if stopped and not busy else 'disabled')
        if running:
            words = {'preparing': snap.get('say') or 'Getting the voice ready', 'paused': 'Paused: a button is gone',
                     'debrief': 'How was it?'}
            text = words.get(snap.get('state'), f"Playing: {snap.get('scene', '')}")
            levels = ', '.join(f'{k} {v}' for k, v in (snap.get('levels') or {}).items())
            zaps = snap.get('zaps') or {}
            text += (f' · {levels}' if levels else '') + f" · zaps {zaps.get('sent', 0)}" + (
                f" ({zaps['failed']} failed)" if zaps.get('failed') else '') + f" · debt {snap.get('debt', 0)}"
        elif snap.get('title'):
            text = f"Over: {snap.get('error') or 'finished'}."
        else:
            text = 'Lie down when you start: the voice says everything else.'
        self.state_text.set(text)
        self._feed_display(snap)

    def _feed_display(self, snap):
        shown = self.display is not None and not self.display.closed
        choice = (self.app.settings.session or {}).get('display', 'auto')
        if snap.get('running') and not shown and choice != 'off' and not getattr(self, '_closed_by_hand', False):
            self.display = StoryDisplay(self.app.root, choice)
            shown = True
        if self.display is not None and self.display.closed and snap.get('running'):
            self._closed_by_hand = True
        if not snap.get('running'):
            self._closed_by_hand = False
        if shown:
            self.display.show(snap)
            if not snap.get('running'):
                display = self.display
                self.app.root.after(6000, lambda: display.close() if not self._busy() else None)

    def _busy(self):
        run = self.app.hub.device_test
        return bool(run is not None and run.running)

    # ------------------------------------------------------------ getting ready
    def _build_ready(self):
        card = Card(self.body, 'Get ready (about 10 minutes for all)',
                    'Measures you, so stories fit. The voice says what to do. Hold B2 for two seconds to skip a part.')
        card.pack(fill='x')
        self.ready_stop = ttk.Button(card.actions, text='Stop', style='Danger.TButton', command=self.stop)
        self.ready_stop.pack(side='right')
        self.ready_start = ttk.Button(card.actions, text='Measure all', style='Accent.TButton',
                                      command=lambda: self.start_ready(None))
        self.ready_start.pack(side='right', padx=(0, S(8)))
        self.ready_say = tk.StringVar()
        wrap_label(card.body, textvariable=self.ready_say, style='Card.TLabel', fill='x')
        grid = ttk.Frame(card.body, style='Card.TFrame')
        grid.pack(fill='x', pady=(S(6), 0))
        grid.columnconfigure(2, weight=1)
        self.ready_rows = {}
        for row, (part, title) in enumerate(READY_PARTS):
            mark = tk.Label(grid, text='·', bg=C.surface, fg=C.muted, font=F.bold, width=8, anchor='w')
            mark.grid(row=row, column=0, sticky='nw', pady=S(3))
            ttk.Label(grid, text=title, style='Card.TLabel', width=24).grid(row=row, column=1, sticky='nw', pady=S(3))
            detail = tk.StringVar()
            wrap_label(grid, textvariable=detail, style='Small.Card.TLabel').grid(row=row, column=2, sticky='ew',
                                                                                 pady=S(3))
            again = ttk.Button(grid, text='Only this', style='Ghost.TButton',
                               command=lambda p=part: self.start_ready([p]))
            again.grid(row=row, column=3, sticky='ne', padx=(S(8), 0))
            self.ready_rows[part] = (mark, detail, again)
        wrap_label(card.body, 'The zaps and the e-stim are real and start low. Hold B1 for half a second to stop.',
                   style='Faint.Card.TLabel', fill='x', pady=(S(6), 0))

    def start_ready(self, parts):
        try:
            self.app.hub.start_getting_ready(parts)
        except Exception as exc:
            self.app.set_error(f'It could not start: {exc}')
            return
        self.app.clear_error()
        self.show_ready(self.app.hub.getting_ready_status())

    def show_ready(self, snap):
        running, busy = bool(snap.get('running')), self._busy()
        self.ready_start.configure(state='disabled' if busy else 'normal')
        self.ready_stop.configure(state='normal' if running else 'disabled')
        self.ready_say.set(snap.get('say') or (snap.get('error') or '').capitalize())
        for part, (mark, detail, again) in self.ready_rows.items():
            result = snap.get('results', {}).get(part)
            again.configure(state='disabled' if busy else 'normal')
            if running and snap.get('part') == part:
                mark.configure(text='now', fg=C.accent)
                detail.set('')
            elif result:
                text, colour = LOOKS.get(result.get('state'), ('', 'muted'))
                mark.configure(text=text, fg=getattr(C, colour))
                detail.set(' '.join(x for x in (result.get('detail', '') + '.', result.get('means', '')) if x))
            else:
                mark.configure(text='·', fg=C.muted)
                detail.set('')

    # ------------------------------------------------------------ toys
    def _build_toys(self):
        card = Card(self.body, 'Toys', 'Where each output sits today, and what else is within reach. Stories ask for '
                                       'a place, such as "tip", and find the right output here.')
        card.pack(fill='x')
        self.toy_rows = ttk.Frame(card.body, style='Card.TFrame')
        self.toy_rows.pack(fill='x')
        self.toy_note = tk.StringVar()
        wrap_label(card.body, textvariable=self.toy_note, fill='x', pady=(S(6), 0))

    def _toy_config(self):
        from ...session.config import SessionConfig
        return SessionConfig.from_settings(self.app.settings.session)

    def fill_toys(self):
        for child in self.toy_rows.winfo_children():
            child.destroy()
        toys, cfg = toybox.load(), self._toy_config()
        self.place_vars, self.today_vars = {}, {}
        for row, output in enumerate(o for o in cfg.outputs if o.ceiling > 0):
            ttk.Label(self.toy_rows, text=output.name, style='Card.TLabel', width=14).grid(row=row, column=0, sticky='w',
                                                                                          pady=S(2))
            var = tk.StringVar(value=toybox.place_of(toys, output.name))
            combo = ttk.Combobox(self.toy_rows, textvariable=var, values=toybox.PLACES, state='readonly', width=18)
            combo.grid(row=row, column=1, sticky='w', pady=S(2))
            combo.bind('<<ComboboxSelected>>', lambda e: self.save_toys())
            self.place_vars[output.name] = var
        ttk.Label(self.toy_rows, text='Strength today', style='Card.TLabel').grid(row=98, column=0, sticky='w',
                                                                                  pady=(S(8), 0))
        self.strength = tk.StringVar(value=f"{toys['strength']} %")
        combo = ttk.Combobox(self.toy_rows, textvariable=self.strength, values=[f'{s} %' for s in toybox.STRENGTHS],
                             state='readonly', width=18)
        combo.grid(row=98, column=1, sticky='w', pady=(S(8), 0))
        combo.bind('<<ComboboxSelected>>', lambda e: self.save_toys())
        ttk.Label(self.toy_rows, text='Vibes and e-stim in every story. Lower lasts longer.',
                  style='Faint.Card.TLabel').grid(row=98, column=2, sticky='w', padx=(S(10), 0), pady=(S(8), 0))
        ticks = ttk.Frame(self.toy_rows, style='Card.TFrame')
        ticks.grid(row=99, column=0, columnspan=3, sticky='w', pady=(S(8), 0))
        ttk.Label(ticks, text='Here today:', style='Card.TLabel').grid(row=0, column=0, sticky='w', padx=(0, S(8)))
        for index, name in enumerate(toybox.HAND_TOYS):
            var = tk.BooleanVar(value=name in toys['today'])
            ttk.Checkbutton(ticks, text=name, variable=var, command=self.save_toys).grid(
                row=index // 5, column=1 + index % 5, sticky='w', padx=(0, S(12)), pady=S(2))
            self.today_vars[name] = var
        self.toy_note.set(' '.join(toybox.clashes(toys, cfg)))

    def save_toys(self):
        toys = {'places': {**toybox.load()['places'], **{k: v.get() for k, v in self.place_vars.items()}},
                'today': [k for k, v in self.today_vars.items() if v.get()],
                'strength': int(self.strength.get().rstrip(' %'))}
        toybox.save(toys)
        self.toy_note.set(' '.join(toybox.clashes(toys, self._toy_config())))
        self.check()

    # ------------------------------------------------------------ updates
    def on_session(self, topic, data):
        if topic == 'session.ready':
            self.show_ready(data)
            if not data.get('running'):
                self.show_story(self.app.hub.story_status())
                self.check()
        elif topic == 'session.story':
            self.show_story(data)
            if not data.get('running'):
                self.show_ready(self.app.hub.getting_ready_status())
                self.rescan()
