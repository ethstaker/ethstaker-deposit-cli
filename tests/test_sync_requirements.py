from scripts.sync_requirements import parse, problems

LOCKED = (
    'click==8.5.1 \\\n'
    '    --hash=sha256:aa \\\n'
    '    --hash=sha256:bb\n'
    "colorama==0.4.6 ; sys_platform == 'win32' \\\n"
    '    --hash=sha256:cc\n'
)


def test_parse_reads_pins_markers_and_hashes() -> None:
    assert parse(LOCKED) == {
        'click==8.5.1': {'sha256:aa', 'sha256:bb'},
        "colorama==0.4.6 ; sys_platform == 'win32'": {'sha256:cc'},
    }


def test_identical_and_extra_hashes_pass() -> None:
    assert problems(parse(LOCKED), parse(LOCKED)) == []
    extra = LOCKED.replace('--hash=sha256:cc', '--hash=sha256:cc \\\n    --hash=sha256:dd')
    assert problems(parse(LOCKED), parse(extra)) == []


def test_missing_hash_version_and_marker_changes_fail() -> None:
    assert problems(parse(LOCKED), parse(LOCKED.replace('    --hash=sha256:aa \\\n', ''))) == [
        'click==8.5.1 lacks 1 hash(es) from uv.lock'
    ]
    assert problems(parse(LOCKED), parse(LOCKED.replace('8.5.1', '8.5.0'))) == [
        'click==8.5.1 is missing',
        'click==8.5.0 is not in uv.lock',
    ]
    assert len(problems(parse(LOCKED), parse(LOCKED.replace("'win32'", "'linux'")))) == 2
