.PHONY: test install uninstall

test:
	python3 -B -m unittest

install uninstall:
	@sh ./install.sh $@
