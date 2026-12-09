import os
import unittest

REFUSED = ("execl", "execle", "execlp", "execlpe", "execv", "execve", "execvp", "execvpe")


def _refuse(*arguments, **options):
    raise AssertionError(
        "a test tried to replace the test process with another program, which ends the suite early with that "
        "program's exit status; run the program in a subprocess or mock the exec call"
    )


for _name in REFUSED:
    setattr(os, _name, _refuse)


class ProcessGuardTests(unittest.TestCase):
    def test_no_test_can_replace_the_test_process(self) -> None:
        for name in REFUSED:
            with self.subTest(call=name), self.assertRaises(AssertionError):
                getattr(os, name)("true", ["true"])
