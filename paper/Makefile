TECTONIC := $(shell command -v tectonic 2>/dev/null)
LATEXMK := $(shell command -v latexmk 2>/dev/null)
BUILD_DIR := build
TARGETS := article supplementary

.PHONY: all clean release $(TARGETS)

all: $(TARGETS)

$(TARGETS):
	@mkdir -p $(BUILD_DIR)
ifdef TECTONIC
	tectonic -o $(BUILD_DIR) $@.tex
else ifdef LATEXMK
	latexmk -pdf -bibtex -interaction=nonstopmode -output-directory=$(BUILD_DIR) $@.tex
else
	pdflatex -interaction=nonstopmode -output-directory=$(BUILD_DIR) $@.tex
	BIBINPUTS=.: BSTINPUTS=.: bibtex $(BUILD_DIR)/$@ || true
	pdflatex -interaction=nonstopmode -output-directory=$(BUILD_DIR) $@.tex
	pdflatex -interaction=nonstopmode -output-directory=$(BUILD_DIR) $@.tex
endif

release: all
	@mkdir -p ../releases
	cp $(BUILD_DIR)/article.pdf ../releases/article.pdf
	cp $(BUILD_DIR)/supplementary.pdf ../releases/supplementary.pdf

clean:
	rm -rf $(BUILD_DIR)
