import { describe, expect, it } from 'vitest'
import type { PendingConfirmation } from '../../lib/api/solStream'
// The server's own list, written by pytest (packages/api tests/contracts/test_field_manifest.py).
import noResumeToolsText from '../../../../../../../packages/shared-types/fixtures/action-gate/_no_resume_tools.json?raw'
import {
  NO_RESUME_TOOLS,
  commandExitStatus,
  commandHeader,
  commandLine,
  hasCommandOutput,
  isCommandTool,
  resumesAfterApproval
} from './commandCard'

const row = (label: string, after: string | null): PendingConfirmation['preview'][number] => ({
  label,
  before: null,
  after
})

function card(tool: string, rows: PendingConfirmation['preview']): PendingConfirmation {
  return { confirmationId: 'c1', tool, summary: 's', preview: rows }
}

describe('the tools SOL resumes after (SOLUSDEV-330: every approval but a few)', () => {
  it('leave out exactly the server’s list (drift guard — regenerate the fixture with pytest)', () => {
    expect([...NO_RESUME_TOOLS].sort()).toEqual(JSON.parse(noResumeToolsText))
  })

  it.each([
    'code.exec',
    'code.run',
    'onshape_fs.test_feature',
    'machine.read_file',
    'hw.add_parts'
  ])('resumes after an approved %s', (tool) => {
    expect(resumesAfterApproval(tool)).toBe(true)
  })

  it('leaves out process input, which wakes SOL instead, and questions, which are answered', () => {
    expect(resumesAfterApproval('code.process_input')).toBe(false)
    expect(resumesAfterApproval('ask_user')).toBe(false)
    expect(isCommandTool('code.process_input')).toBe(true)
  })
})

describe('isCommandTool', () => {
  it.each([
    'code.exec',
    'code.process_start',
    'code.run',
    'code.test',
    'code.install',
    'code.create_environment',
    'code.profile_capture',
    'code.process_input'
  ])('treats %s as a command card', (tool) => {
    expect(isCommandTool(tool)).toBe(true)
  })

  it.each(['onshape.set_variable', 'code.process_stop', 'code.profile_delete', 'code.plan'])(
    'does not treat %s as a command card',
    (tool) => {
      expect(isCommandTool(tool)).toBe(false)
    }
  )

  it('streams output only for exec, run and test', () => {
    expect(hasCommandOutput('code.exec')).toBe(true)
    expect(hasCommandOutput('code.run')).toBe(true)
    expect(hasCommandOutput('code.test')).toBe(true)
    expect(hasCommandOutput('drive.step')).toBe(true)
    expect(hasCommandOutput('code.process_start')).toBe(false)
    expect(hasCommandOutput('code.process_input')).toBe(false)
  })
})

describe('commandHeader for code.process_input (§11.2 card rows)', () => {
  it('names the process from its `process` row', () => {
    const header = commandHeader(
      card('code.process_input', [
        row('process', 'calibrate.sh'),
        row('prompt', 'Ready? [y/n]'),
        row('input', 'y')
      ])
    )
    expect(header).toEqual({ program: 'calibrate.sh', risks: [], sandboxed: false })
  })

  it('reads a path-like process row as its basename', () => {
    const header = commandHeader(card('code.process_input', [row('process', '/opt/bin/flash')]))
    expect(header?.program).toBe('flash')
  })
})

describe('commandHeader', () => {
  it('reads the program basename, risk badges and sandbox from the rows', () => {
    const header = commandHeader(
      card('code.exec', [
        row('program', '/opt/ros/jazzy/bin/colcon'),
        row('command', '["colcon","build"]'),
        row('sandbox', 'sandbox-exec — writes limited to the workspace, temp and tool caches'),
        row('risk', 'network, project_scripts')
      ])
    )
    expect(header).toEqual({
      program: 'colcon',
      risks: ['network', 'project_scripts'],
      sandboxed: true
    })
  })

  it('falls back to argv[0] of the command row for older tools', () => {
    const header = commandHeader(
      card('code.run', [row('command', '["/w/.venv/bin/python","main.py"]'), row('cwd', '.')])
    )
    expect(header).toEqual({ program: 'python', risks: [], sandboxed: false })
  })

  it('reads argv[0] from the first chunk of a chunked command', () => {
    const header = commandHeader(
      card('code.exec', [row('command 1/2', '["/usr/bin/ma\\"ke","-j8","targ'), row('cwd', '.')])
    )
    expect(header?.program).toBe('ma"ke')
  })

  it('shows no risk badges for "none flagged" and ignores malformed tokens', () => {
    expect(commandHeader(card('code.exec', [row('risk', 'none flagged')]))?.risks).toEqual([])
    expect(
      commandHeader(card('code.exec', [row('risk', 'network, <b>x</b>, install')]))?.risks
    ).toEqual(['network', 'install'])
  })

  it('reads the landlock sandbox kind as sandboxed', () => {
    expect(
      commandHeader(card('code.exec', [row('sandbox', 'landlock — writes limited')]))?.sandboxed
    ).toBe(true)
  })

  it('returns null for a non-command card', () => {
    expect(commandHeader(card('onshape.set_variable', [row('program', '/bin/x')]))).toBeNull()
  })

  it('has no program when neither row can be read', () => {
    expect(commandHeader(card('code.exec', [row('command', 'not json')]))?.program).toBeNull()
  })
})

describe('commandLine', () => {
  it('reads the arguments after argv[0] and the working folder', () => {
    const line = commandLine(
      card('code.run', [
        row('command', '["/usr/bin/make","selftest"]'),
        row('cwd', '/w/SolCmdTest')
      ])
    )
    expect(line).toEqual({ args: ['selftest'], cwd: '/w/SolCmdTest', hasHidden: false })
  })

  it('quotes an argument a shell would split or expand', () => {
    const line = commandLine(card('code.exec', [row('command', '["echo","a b","it\'s","$HOME"]')]))
    expect(line.args).toEqual(["'a b'", "'it'\\''s'", "'$HOME'"])
  })

  it('has no arguments for a chunked, unparseable or non-array command', () => {
    expect(commandLine(card('code.exec', [row('command 1/2', '["make","-j8"')])).args).toBeNull()
    expect(commandLine(card('code.exec', [row('command', 'not json')])).args).toBeNull()
    expect(commandLine(card('code.exec', [row('command', '{"a":1}')])).args).toBeNull()
    expect(commandLine(card('code.exec', [row('command', '["make",3]')])).args).toBeNull()
  })

  it('shows bidi, zero-width and control characters as visible markers and flags them', () => {
    const argv = JSON.stringify(['rm', 'safe\u202Etxt.sh', 'a\u200Bb', 'x\ny'])
    const line = commandLine(card('code.exec', [row('command', argv)]))
    expect(line.args).toEqual(["'safe⟨U+202E⟩txt.sh'", "'a⟨U+200B⟩b'", "'x⟨U+000A⟩y'"])
    expect(line.hasHidden).toBe(true)
  })

  it('flags a hidden character in the program row', () => {
    const line = commandLine(card('code.exec', [row('program', '/bin/l\u2066s')]))
    expect(line.hasHidden).toBe(true)
  })

  it('has no cwd when the row is missing', () => {
    expect(commandLine(card('code.exec', [])).cwd).toBeNull()
  })
})

describe('commandExitStatus', () => {
  it('reports the exit code of a command that ran and succeeded', () => {
    expect(commandExitStatus({ ok: true, value: { ok: true, exit_code: 0, reason: null } })).toBe(
      'exited 0'
    )
  })

  it('reports the exit code of a command that ran and failed (server shape ok:false)', () => {
    expect(commandExitStatus({ ok: true, value: { ok: false, exit_code: 2, reason: null } })).toBe(
      'exited 2'
    )
  })

  it('reports a timeout before the exit code', () => {
    expect(
      commandExitStatus({ ok: true, value: { ok: false, exit_code: -9, timed_out: true } })
    ).toBe('timed out')
  })

  it('reports a server refusal with its reason when nothing ran', () => {
    expect(
      commandExitStatus({
        ok: true,
        value: { ok: false, exit_code: null, reason: 'sandbox unavailable: x' }
      })
    ).toBe('refused: sandbox unavailable: x')
  })

  it('says not run for a refusal without a reason', () => {
    expect(commandExitStatus({ ok: true, value: { ok: false, exit_code: null } })).toBe(
      'refused: not run'
    )
  })

  it('caps a long refusal reason', () => {
    const status = commandExitStatus({ ok: true, value: { ok: false, reason: 'x'.repeat(500) } })
    expect(status).toBe(`refused: ${'x'.repeat(200)}`)
  })

  it('says finished when the outcome carries no exit code', () => {
    expect(commandExitStatus({ ok: true })).toBe('finished')
  })
})
