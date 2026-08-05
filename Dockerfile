# syntax=docker/dockerfile:1
#
# Production image for Atlasflow Deploy.
# Stage 1 builds the Jekyll site; stage 2 serves the static output with nginx.
# See https://atlasflow.com/docs/deploy/configuration for the runtime contract.

# ---------------------------------------------------------------------------
# Build: render _site with Jekyll
# ---------------------------------------------------------------------------
FROM ruby:3.3-alpine3.20 AS build

# Production build: enables jekyll-seo-tag canonical URLs, sitemap, feed.
ENV JEKYLL_ENV=production \
    BUNDLE_PATH=/usr/local/bundle \
    BUNDLE_WITHOUT=development:test
# jekyll-github-metadata (pulled in by the github-pages gem) resolves the repo
# from git metadata, which is not in the build context.
ENV PAGES_REPO_NWO=Agora-Demo/agora-demo.github.io

WORKDIR /src

RUN apk add --no-cache build-base

COPY Gemfile Gemfile.lock* ./
RUN bundle install --jobs 4 --retry 3

COPY . .

# Optional build variable. Absolute URLs (canonical, og:image, JSON-LD) come
# from `url` in _config.yml, which still points at the GitHub Pages domain.
# Set SITE_URL to the Atlasflow hostname to override it without editing config.
ARG SITE_URL=""
RUN set -eu; \
    if [ -n "$SITE_URL" ]; then \
      printf 'url: "%s"\n' "$SITE_URL" > /tmp/_config.site_url.yml; \
      bundle exec jekyll build --config _config.yml,/tmp/_config.site_url.yml \
        --destination /site --trace; \
    else \
      bundle exec jekyll build --destination /site --trace; \
    fi

# ---------------------------------------------------------------------------
# Runtime: nginx as a non-root, foreground PID 1
# ---------------------------------------------------------------------------
FROM nginxinc/nginx-unprivileged:1.27-alpine

# Atlasflow injects PORT=3000; the default keeps the image runnable standalone.
ENV PORT=3000 \
    NGINX_ENVSUBST_FILTER=PORT

COPY deploy/nginx.conf /etc/nginx/nginx.conf
COPY deploy/nginx.conf.template /etc/nginx/templates/default.conf.template
COPY --from=build /site /usr/share/nginx/html

# Documentation only — Atlasflow routes via $PORT.
EXPOSE 3000

# Stays in the foreground as PID 1, handles SIGTERM, exits 0.
# `-e stderr` covers the startup window before nginx.conf is parsed, when nginx
# would otherwise try to open its compiled-in default error log.
CMD ["nginx", "-e", "stderr", "-g", "daemon off;"]
