SELECT title,url,wp_modified_at,body,content_sha256
FROM arbw.published_article_body
WHERE site_id=$1::text AND wp_post_id=$2::bigint;