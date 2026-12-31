from app.database import db


CAROUSEL_SIZE = 8


class AuctionImage(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    auction_id = db.Column(
        db.Integer, db.ForeignKey("auction.id", ondelete="CASCADE"), nullable=False
    )
    filename = db.Column(db.String(255), nullable=False)
    content_type = db.Column(db.String(32), nullable=False)
    data = db.Column(db.LargeBinary, nullable=True)
    cloud_url = db.Column(db.String(2048), nullable=True)
    cloud_public_id = db.Column(db.String(255), nullable=True)
    # Order in the home carousel chosen from the private area; NULL if not chosen.
    carousel_position = db.Column(db.Integer, nullable=True)

    auction = db.relationship("Auction", back_populates="photos")
