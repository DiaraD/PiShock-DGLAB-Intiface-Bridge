"""Voice page: install the voice, speech and microphone settings, voices, the line bank."""
from __future__ import annotations

import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from ...play.audio import fresh_devices, input_devices, output_devices
from ...play.config import TONES, VOICE_NAME, PlayConfig
from ..theme import C, F, S
from ..widgets import Card, LevelBar, Segmented, Switch
from .base import Page, wrap_label

WHISPER_MODELS = (("small", "Small (fast)"), ("medium", "Medium"), ("large-v3-turbo", "Large (best, slower)"))
DEFAULT_DEVICE = 'Windows default device'
DEFAULT_MIC = 'Windows default microphone'


class VoicePage(Page):
    def build(self):
        app = self.app
        self.job = None
        self.installer = app.voice_installer()
        play = PlayConfig.from_dict({k: v for k, v in (app.settings.play or {}).items()}) \
            if self._play_valid() else PlayConfig()

        # ------------------------------------------------------------ install
        box = Card(self.body, 'Voice install', 'Downloads about 9 GB once; sessions then run offline.')
        box.pack(fill='x')
        wrap_label(box.body, 'Installs Chatterbox (a voice that can sound angry, warm or teasing), Whisper '
                             '(dictation) and Kokoro (to record the approved voice blend) into a private folder. '
                             'Nothing else on this PC is changed.', fill='x', pady=(0, S(10)))
        buttons = ttk.Frame(box.body, style='Card.TFrame')
        buttons.pack(fill='x')
        self.install_button = ttk.Button(buttons, text='Install voice', style='Accent.TButton',
                                         command=lambda: self.start_install(False))
        self.install_button.pack(side='left')
        self.repair_button = ttk.Button(buttons, text='Repair', command=lambda: self.start_install(True))
        self.repair_button.pack(side='left', padx=(S(8), 0))
        self.stop_button = ttk.Button(buttons, text='Stop', command=self.stop_install)
        self.stop_button.pack(side='left', padx=(S(8), 0))
        self.remove_button = ttk.Button(buttons, text='Remove', style='Danger.TButton', command=self.remove)
        self.remove_button.pack(side='right')
        self.install_text = tk.StringVar()
        wrap_label(box.body, textvariable=self.install_text, fill='x', pady=(S(10), S(4)))
        self.bar = ttk.Progressbar(box.body, mode='determinate', maximum=100,
                                   style='Accent.Horizontal.TProgressbar')
        self.bar.pack(fill='x')
        self.log_box = tk.Text(box.body, height=8, bg=C.surface2, fg=C.muted, font=F.mono, relief='flat',
                               wrap='none', highlightthickness=0)
        self.log_box.pack(fill='x', pady=(S(8), 0))
        self.log_box.configure(state='disabled')
        self.gap()

        # ------------------------------------------------------------ speech
        speech = Card(self.body, 'Speech', 'What the relay says, and how.')
        speech.pack(fill='x')
        self.enabled = tk.BooleanVar(value=play.enabled)
        Switch(speech.actions, self.enabled, command=lambda: self.apply(enabled=self.enabled.get())).pack()
        grid = ttk.Frame(speech.body, style='Card.TFrame')
        grid.pack(fill='x')
        self._row(grid, 0, 'Engine', Segmented(grid, (('chatterbox', 'Chatterbox'), ('kokoro', 'Kokoro'),
                                                       ('none', 'Cues only')), play.engine,
                                                lambda v: self.apply(engine=v), bg=C.surface))
        self._row(grid, 1, 'Listening on', Segmented(grid, (('speaker', 'PC speaker'), ('headphones', 'Headphones')),
                                                      play.output, lambda v: self.apply(output=v), bg=C.surface))
        self.device_choice = tk.StringVar(value='')
        self.device_box = ttk.Combobox(grid, textvariable=self.device_choice, state='readonly', width=44)
        self.device_box.bind('<<ComboboxSelected>>', lambda _e: self.choose_device())
        self._row(grid, 2, 'Sound to', self.device_box)
        self.refresh_button = ttk.Button(grid, text='Refresh devices', style='Ghost.TButton',
                                         command=self.refresh_devices)
        self.refresh_button.grid(row=2, column=2, sticky='w', padx=(S(8), 0))
        self._devices: list[tuple[str, str]] = []
        self._fill_devices(play.speaker)
        wrap_label(speech.body, 'PC speaker: the microphone is muted while the bridge talks, so it doesn’t hear '
                                'itself. Headphones: the microphone stays open all the time. Sound to: the '
                                'device the voice plays on (e.g. your headset instead of the PC speakers).',
                   style='Faint.Card.TLabel', fill='x', pady=(S(6), 0))
        self.speech_status = tk.StringVar(value='')
        wrap_label(speech.body, textvariable=self.speech_status, fill='x', pady=(S(8), 0))
        test = ttk.Frame(speech.body, style='Card.TFrame')
        test.pack(fill='x', pady=(S(10), 0))
        self.test_text = tk.StringVar(value="Good. That's the one.")
        ttk.Entry(test, textvariable=self.test_text, width=36).pack(side='left', fill='x', expand=True)
        self.test_tone = Segmented(test, [(t, t) for t in TONES], 'praise', None, bg=C.surface)
        self.test_tone.pack(side='left', padx=(S(8), 0))
        test = ttk.Frame(speech.body, style='Card.TFrame')          # its own row: six tones fill the first
        test.pack(fill='x', pady=(S(8), 0))
        ttk.Button(test, text='Speak', command=self.speak).pack(side='left')
        ttk.Button(test, text='Bad take', style='Ghost.TButton', command=self.reject).pack(side='left',
                                                                                         padx=(S(8), 0))
        self.speak_status = tk.StringVar(value='')
        self._speak_id = None
        wrap_label(speech.body, textvariable=self.speak_status, style='Faint.Card.TLabel', fill='x',
                   pady=(S(6), 0))
        self.gap()

        # ------------------------------------------------------------ microphone
        mic = Card(self.body, 'Microphone', 'Dictation: what you say is written out and given to the relay, '
                                            'which passes it on to the Master. Nothing is recorded.')
        mic.pack(fill='x')
        self.mic_on = tk.BooleanVar(value=play.mic_enabled)
        Switch(mic.actions, self.mic_on, command=lambda: self.apply(mic_enabled=self.mic_on.get())).pack()
        grid = ttk.Frame(mic.body, style='Card.TFrame')
        grid.pack(fill='x')
        self._row(grid, 0, 'Accuracy', Segmented(grid, WHISPER_MODELS, play.whisper_model,
                                                  lambda v: self.apply(whisper_model=v), bg=C.surface))
        self.mic_choice = tk.StringVar(value='')
        self.mic_box = ttk.Combobox(grid, textvariable=self.mic_choice, state='readonly', width=44)
        self.mic_box.bind('<<ComboboxSelected>>', lambda _e: self.choose_mic())
        self._row(grid, 1, 'Listen with', self.mic_box)
        # the same refresh next to the microphone, where people look for it
        self.refresh_mics_button = ttk.Button(grid, text='Refresh devices', style='Ghost.TButton',
                                              command=self.refresh_devices)
        self.refresh_mics_button.grid(row=1, column=2, sticky='w', padx=(S(8), 0))
        self._mics: list[tuple[str, str]] = []
        self._fill_mics(play.mic_device)
        wrap_label(mic.body, 'Listen with: the microphone to use, e.g. your headset’s. With a headset, also pick '
                             'it under Sound to and set Listening on to Headphones. Speak: the Level bar should '
                             'move and “Heard” should show your words.',
                   style='Faint.Card.TLabel', fill='x', pady=(S(6), 0))
        level_row = ttk.Frame(mic.body, style='Card.TFrame')
        level_row.pack(fill='x', pady=(S(8), 0))
        ttk.Label(level_row, text='Level', style='Card.TLabel', width=14).pack(side='left')
        self.level = LevelBar(level_row, width=220, height=8)
        self.level.pack(side='left')
        self.level_text = ttk.Label(level_row, text='', style='Faint.Card.TLabel', width=16)  # fixed: no jumping
        self.level_text.pack(side='left', padx=(S(8), 0))
        self.heard = tk.StringVar(value='')
        wrap_label(mic.body, textvariable=self.heard, fill='x', pady=(S(8), 0))
        self.gap()

        # ------------------------------------------------------------ voices
        voices = Card(self.body, 'Voices', 'Each voice is a short, clean recording Chatterbox copies. '
                                            'The relay can switch between them.')
        voices.pack(fill='x')
        ttk.Button(voices.actions, text='From a WAV file…', style='Ghost.TButton',
                   command=self.add_wav).pack(side='left')
        ttk.Button(voices.actions, text='From a Kokoro voice…', style='Ghost.TButton',
                   command=self.add_kokoro).pack(side='left', padx=(S(6), 0))
        self.voice_rows = ttk.Frame(voices.body, style='Card.TFrame')
        self.voice_rows.pack(fill='x')
        self.gap()

        # ------------------------------------------------------------ bank
        bank = Card(self.body, 'Line bank', 'Every line said once is kept, so it plays at once next time; '
                                            'the best of its takes is played. Bad take removes the one just '
                                            'heard and records a new one.')
        bank.pack(fill='x')
        ttk.Button(bank.actions, text='Clear', style='Ghost.TButton', command=self.clear_bank).pack()
        self.bank_text = tk.StringVar(value='')
        wrap_label(bank.body, textvariable=self.bank_text, fill='x')

        app.on('audio', self.on_audio)
        self.refresh()

    # ------------------------------------------------------------ helpers
    def _play_valid(self) -> bool:
        try:
            PlayConfig.from_dict(self.app.settings.play or {})
            return True
        except (ValueError, TypeError):
            return False

    def refresh_devices(self):
        """Read the sound devices again (a headset switched on after the bridge started), in the background."""
        play = PlayConfig.from_dict(self.app.settings.play or {})
        for button in (self.refresh_button, self.refresh_mics_button):
            button.state(['disabled'])

        def work():
            from ...play.player import worker_path
            outs = fresh_devices('output', play.python, str(worker_path()))
            ins = fresh_devices('input', play.python, str(worker_path()))
            self.app.root.after(0, lambda: self._refreshed(outs, ins))
        threading.Thread(target=work, daemon=True, name='DeviceRefresh').start()

    def _refreshed(self, outs, ins):
        try:
            for button in (self.refresh_button, self.refresh_mics_button):
                button.state(['!disabled'])
        except tk.TclError:
            return
        play = self.app.settings.play or {}
        self._fill_devices(play.get('speaker', ''), outs)
        self._fill_mics(play.get('mic_device', ''), ins)
        found = 'from the voice environment' if outs is not None else 'from the bridge (the voice environment did not answer)'
        self.app.log(f'Sound devices read again {found}: {len(self._devices)} outputs, {len(self._mics)} microphones',
                     source='play')

    def _fill_devices(self, current: str, found=None):
        """The output devices Windows has now; the saved one is kept even if it is unplugged."""
        self._devices = found if found is not None else output_devices()
        labels = [DEFAULT_DEVICE] + [name for _value, name in self._devices]
        shown = DEFAULT_DEVICE
        if current:
            shown = next((name for value, name in self._devices if value == current), None)
            if shown is None:
                shown = f'{current} (not found now)'
                labels.append(shown)
        self.device_box.configure(values=labels)
        self.device_choice.set(shown)

    def _fill_mics(self, current: str, found=None):
        """The microphones Windows has now; the saved one is kept even if it is unplugged."""
        self._mics = found if found is not None else input_devices()
        labels = [DEFAULT_MIC] + [name for _value, name in self._mics]
        shown = DEFAULT_MIC
        if current:
            shown = next((name for value, name in self._mics if value == current), None)
            if shown is None:
                shown = f'{current} (not found now)'
                labels.append(shown)
        self.mic_box.configure(values=labels)
        self.mic_choice.set(shown)

    def choose_mic(self):
        label = self.mic_choice.get()
        if label.endswith(' (not found now)'):
            return
        value = '' if label == DEFAULT_MIC else next((v for v, name in self._mics if name == label), None)
        if value is None:
            return
        if value != (self.app.settings.play or {}).get('mic_device', ''):
            self.apply(mic_device=value)

    def choose_device(self):
        label = self.device_choice.get()
        if label.endswith(' (not found now)'):
            return
        value = '' if label == DEFAULT_DEVICE else next((v for v, name in self._devices if name == label), None)
        if value is None:
            return
        if value != (self.app.settings.play or {}).get('speaker', ''):
            self.apply(speaker=value)

    def _row(self, grid, row, label, widget):
        ttk.Label(grid, text=label, style='Card.TLabel', width=14).grid(row=row, column=0, sticky='w', pady=S(4))
        widget.grid(row=row, column=1, sticky='w', pady=S(4))

    def apply(self, **changes) -> bool:
        ok = self.app.apply_play_settings(**changes)
        self.refresh()
        return ok

    def on_show(self):
        self._fill_devices((self.app.settings.play or {}).get('speaker', ''))
        self._fill_mics((self.app.settings.play or {}).get('mic_device', ''))
        self.refresh()

    def refresh(self):
        play = self.app.settings.play or {}
        installed = self.installer.installed()
        running = self.job is not None and not self.job.done.is_set()
        if not running:
            if installed:
                state = self.installer.state()
                gpu = state.get('gpu')
                where = f"graphics card {gpu['name']}" if gpu else 'the processor (no NVIDIA card found)'
                self.install_text.set(f"Installed {state.get('installed_at', '')} for {where}. "
                                      f"Folder: {self.installer.home}")
                self.bar['value'] = 100
            elif self.job is None:
                self.install_text.set(f'Not installed. Folder: {self.installer.home}')
                self.bar['value'] = 0
        self.install_button.configure(state='disabled' if running or installed else 'normal')
        self.repair_button.configure(state='disabled' if running or not installed else 'normal')
        self.stop_button.configure(state='normal' if running else 'disabled')
        self.remove_button.configure(state='disabled' if running else 'normal')
        status = self.app.hub.play_status()
        if not play.get('enabled'):
            self.speech_status.set('Speech is off.')
        else:
            extra = f" · voice {status['voice']}" if status.get('voice') else ''
            extra += f" · sound to {status['speaker']}" if status.get('speaker') else ''
            self.speech_status.set(f"{status.get('detail', '')}{extra}")
        self._fill_voices()
        audio = self.app.hub.audio
        if audio is not None:
            bank = audio.bank()
            pending = f", {bank['pending']} being made" if bank.get('pending') else ''
            self.bank_text.set(f"{len(bank['lines'])} lines ready ({bank.get('bytes', 0) / 1e6:.0f} MB){pending}.")
        else:
            self.bank_text.set('Available while speech is on.')

    def _fill_voices(self):
        for child in self.voice_rows.winfo_children():
            child.destroy()
        try:
            cfg = PlayConfig.from_dict(self.app.settings.play or {})
        except (ValueError, TypeError):
            return
        current = cfg.first_voice()
        for name, entry in cfg.all_voices().items():
            row = ttk.Frame(self.voice_rows, style='Card.TFrame')
            row.pack(fill='x', pady=S(3))
            ttk.Label(row, text=('● ' if name == current else '○ ') + name, style='Card.TLabel',
                      width=18).pack(side='left')
            source = entry.get('reference_wav') or (f"Kokoro {entry.get('voice')}" if cfg.engine == 'kokoro'
                                                     else 'built-in voice')
            ttk.Label(row, text=Path(source).name if entry.get('reference_wav') else source,
                      style='Faint.Card.TLabel').pack(side='left', fill='x', expand=True)
            ttk.Button(row, text='Test', style='Small.TButton',
                       command=lambda n=name: self.speak(voice=n)).pack(side='right')
            if cfg.voices:
                ttk.Button(row, text='Remove', style='Small.TButton',
                           command=lambda n=name: self.remove_voice(n)).pack(side='right', padx=(S(6), 0))
                if name != current:
                    ttk.Button(row, text='Use', style='Small.TButton',
                               command=lambda n=name: self.apply(default_voice=n)).pack(side='right',
                                                                                         padx=(S(6), 0))

    # ------------------------------------------------------------ actions
    def speak(self, voice=None):
        try:
            result = self.app.hub.play_speak(self.test_text.get(), self.test_tone.value, voice)
        except ValueError as exc:
            self.app.set_error(str(exc))
            return
        if not result.get('queued'):
            self._speak_id = None
            self.speak_status.set('')
            self.app.set_error('Speech is off: turn it on above (after installing the voice).')
            return
        self._speak_id = result.get('speech')
        status = self.app.hub.play_status()
        self.speak_status.set('Waiting for the voice model to load; the line plays once it is ready…'
                              if status.get('loading') else 'Making the line…')

    def reject(self):
        """The last line sounded off: delete that take; a new one is recorded."""
        try:
            result = self.app.hub.play_bank('reject')
        except (ConnectionError, ValueError) as exc:
            self.app.set_error(str(exc))
            return
        if result.get('rejected'):
            self.app.log(f"Take of \"{result['text']}\" removed; recording a new one", source='play')
        else:
            self.app.set_error(f"Nothing to remove ({result.get('reason', 'no take')})")

    def on_audio(self, topic, data):
        if topic == 'hear.level':
            db = float(data.get('db', -90))
            self.level.set(max(0.0, min(100.0, (db + 70) * 100 / 70)), C.faint if data.get('muted') else None)
            self.level_text.configure(text=f'{db:.0f} dB' + (' (muted)' if data.get('muted') else ''))
        elif topic == 'hear.text':
            self.heard.set(f"Heard: “{data.get('text', '')}”")
        elif topic in ('play.state', 'play.prepared', 'play.voice'):
            self.refresh()
        elif topic == 'play.speaking' and self._speak_id is not None and data.get('id') == self._speak_id:
            self.speak_status.set(f"Playing on {self.app.hub.play_status().get('speaker') or 'the speaker'}…")
        elif topic == 'play.spoken' and self._speak_id is not None and data.get('id') == self._speak_id:
            self._speak_id = None
            if data.get('error'):
                self.speak_status.set(f"Not spoken: {data['error']}")
            elif data.get('interrupted'):
                self.speak_status.set('Cut off (stopped or a cue played).')
            else:
                self.speak_status.set('Played. Heard nothing? Check “Sound to” and the volume of that device.')

    def _new_voice(self, name, entry):
        voices = dict((self.app.settings.play or {}).get('voices') or {})
        if not voices:
            voices = {'default': {'voice': (self.app.settings.play or {}).get('voice', 'bm_fable,bm_george'),
                                  'reference_wav': (self.app.settings.play or {}).get('reference_wav', '')}}
        voices[name] = entry
        self.apply(voices=voices)

    def _ask_name(self, suggestion):
        name = simpledialog.askstring('Voice name', 'Name for this voice (letters, numbers, spaces):',
                                      initialvalue=suggestion, parent=self.body)
        if name and not VOICE_NAME.match(name.strip()):
            self.app.set_error('A voice name is 1–40 letters, numbers, spaces, dots, dashes or underscores.')
            return None
        return name.strip() if name else None

    def add_wav(self):
        path = filedialog.askopenfilename(title='A clean recording of the voice (5–15 s)',
                                          filetypes=[('WAV audio', '*.wav'), ('All files', '*.*')])
        if not path:
            return
        name = self._ask_name(Path(path).stem[:40])
        if name:
            self._new_voice(name, {'reference_wav': path})

    def add_kokoro(self):
        play = self.app.settings.play or {}
        python = play.get('kokoro_python') or play.get('python')
        if not python:
            self.app.set_error('Install the voice first.')
            return
        voice = simpledialog.askstring('Kokoro voice', 'Kokoro voice or blend (e.g. bm_george or bf_emma,bm_fable):',
                                       initialvalue='bm_george', parent=self.body)
        if not voice:
            return
        name = self._ask_name(voice.replace(',', '+')[:40])
        if not name:
            return
        out = self.installer.home / 'voices' / f'{name}.wav'
        self.app.log(f'Recording voice "{name}" with Kokoro {voice}…', source='play')

        def work():
            from ...play.install import record_reference
            from ...play.player import worker_env
            try:
                record_reference(python, voice.strip(), out, worker_env(PlayConfig.from_dict(play)))
                self.app.root.after(0, lambda: self._new_voice(name, {'voice': voice.strip(),
                                                                      'reference_wav': str(out)}))
                self.app.root.after(0, lambda: self.app.log(f'Voice "{name}" added', source='play'))
            except Exception as exc:
                self.app.root.after(0, lambda e=exc: self.app.set_error(f'Recording the voice failed: {e}'))
        threading.Thread(target=work, daemon=True, name='VoiceRecord').start()

    def remove_voice(self, name):
        play = self.app.settings.play or {}
        voices = {k: v for k, v in (play.get('voices') or {}).items() if k != name}
        changes = {'voices': voices}
        if play.get('default_voice') == name:
            changes['default_voice'] = next(iter(voices), '')
        self.apply(**changes)

    def clear_bank(self):
        if self.app.hub.audio is None:
            return
        if messagebox.askyesno('Clear the line bank', 'Delete every prepared line? They are made again when '
                                                      'needed.', parent=self.body):
            self.app.hub.play_bank('clear')
            self.refresh()

    # ------------------------------------------------------------ install
    def start_install(self, repair: bool):
        from ...play.install import BackgroundInstall
        if self.job is not None and not self.job.done.is_set():
            return
        self.job = BackgroundInstall(self.installer, repair=repair)
        self.app.log('Voice install started' + (' (repair)' if repair else ''), source='play')
        self.refresh()
        self._poll()

    def stop_install(self):
        if self.job is not None:
            self.job.cancel()

    def remove(self):
        if not messagebox.askyesno('Remove the voice', f'Delete {self.installer.home} and turn speech off? '
                                                       'Your settings for tones and voices are kept.',
                                   parent=self.body):
            return
        self.apply(enabled=False)
        self.installer.remove()
        self.job = None
        self.app.log('Voice removed', source='play')
        self.refresh()

    def _poll(self):
        job = self.job
        if job is None:
            return
        index, total, text, fraction = job.step
        self.bar['value'] = 100 * (index + (fraction or 0)) / max(1, total)
        self.install_text.set(f'Step {min(index + 1, total)} of {total}: {text}…' if not job.done.is_set()
                              else (job.error or 'Installed.'))
        self.log_box.configure(state='normal')
        self.log_box.delete('1.0', 'end')
        self.log_box.insert('end', '\n'.join(job.lines[-200:]))
        self.log_box.see('end')
        self.log_box.configure(state='disabled')
        if not job.done.is_set():
            self.app.root.after(400, self._poll)
            return
        if job.error:
            self.app.set_error(f'Voice install: {job.error}')
            self.app.log(f'Voice install: {job.error}', source='play', level='warn')
        else:
            self.app.settings.play = self.installer.play_settings(self.app.settings.play)
            self.app.persist()
            self.app.log('Voice installed; speech is on', source='play')
            self.enabled.set(True)
        self.refresh()
